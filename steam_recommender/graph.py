"""Neo4j connections, graph import, game search, and shared connections."""

import argparse
import datetime
import json
import math
import os
from pathlib import Path

from dotenv import load_dotenv
from neo4j import GraphDatabase


EXCLUDED_TAGS = ["Sexual Content", "Nudity", "Hentai", "NSFW"]


IMPORT_QUERY = """
UNWIND $games AS row
MERGE (game:Game {appid: row.appid})
SET game.name = row.name,
    game.release_date = date(row.release_date),
    game.price = row.price,
    game.positive = row.positive,
    game.negative = row.negative,
    game.pct_pos_total = row.pct_pos_total,
    game.num_reviews_total = row.num_reviews_total
WITH game, row
OPTIONAL MATCH (game)-[old:HAS_GENRE|HAS_TAG|DEVELOPED_BY|PUBLISHED_BY]->()
DELETE old
WITH DISTINCT game, row
FOREACH (name IN row.genres |
    MERGE (genre:Genre {name: name})
    MERGE (game)-[:HAS_GENRE]->(genre)
)
FOREACH (name IN keys(row.tags) |
    MERGE (tag:Tag {name: name})
    MERGE (game)-[link:HAS_TAG]->(tag)
    SET link.votes = row.tags[name]
)
FOREACH (name IN row.developers |
    MERGE (developer:Developer {name: name})
    MERGE (game)-[:DEVELOPED_BY]->(developer)
)
FOREACH (name IN row.publishers |
    MERGE (publisher:Publisher {name: name})
    MERGE (game)-[:PUBLISHED_BY]->(publisher)
)
"""


def connect():
    """Read local settings; exported environment variables take precedence."""
    load_dotenv(Path(__file__).resolve().parent.parent / ".env", interpolate=False)
    required = ["NEO4J_URI", "NEO4J_USERNAME", "NEO4J_PASSWORD", "NEO4J_DATABASE"]
    missing = [key for key in required if not os.environ.get(key)]
    if missing:
        raise ValueError(f"Set {', '.join(missing)} in .env or your environment")
    driver = GraphDatabase.driver(
        os.environ["NEO4J_URI"],
        auth=(os.environ["NEO4J_USERNAME"], os.environ["NEO4J_PASSWORD"]),
    )
    return driver


def list_genres(tx):
    """List genres attached to games, excluding unused attribute nodes."""
    return [record["name"] for record in tx.run(
        "MATCH (game:Game)-[:HAS_GENRE]->(genre:Genre) "
        "WHERE NOT EXISTS { MATCH (game)-[:HAS_TAG]->(tag:Tag) "
        "WHERE tag.name IN $excluded_tags } "
        "RETURN DISTINCT genre.name AS name ORDER BY name",
        excluded_tags=EXCLUDED_TAGS,
    )]


def search_games(tx, name="", genre=None, max_price=None, min_rating=None, limit=51, min_date=None, min_reviews=None):
    """Combine optional filters; missing ratings only pass when no minimum is set."""
    if max_price is not None and (not math.isfinite(max_price) or max_price < 0):
        raise ValueError("Maximum price must be finite and nonnegative")
    if min_rating is not None and not 0 <= min_rating <= 100:
        raise ValueError("Minimum rating must be between 0 and 100")
    if type(limit) is not int or limit < 1:
        raise ValueError("Result limit must be a positive integer")
    if min_date is not None and not isinstance(min_date, datetime.date):
        raise ValueError("Minimum date must be a date object")
    if min_reviews is not None and (not isinstance(min_reviews, int) or min_reviews < 0):
        raise ValueError("Minimum reviews must be a nonnegative integer")
    result = tx.run(
        """
        MATCH (game:Game)
        WHERE toLower(game.name) CONTAINS toLower($name)
          AND NOT EXISTS {
              MATCH (game)-[:HAS_TAG]->(tag:Tag) WHERE tag.name IN $excluded_tags
          }
          AND ($genre IS NULL OR EXISTS {
              MATCH (game)-[:HAS_GENRE]->(:Genre {name: $genre})
          })
          AND ($max_price IS NULL OR game.price <= $max_price)
          AND ($min_rating IS NULL OR game.pct_pos_total >= $min_rating)
          AND ($min_date IS NULL OR game.release_date >= date($min_date))
          AND ($min_reviews IS NULL OR game.num_reviews_total >= $min_reviews)
        WITH game
        ORDER BY coalesce(game.num_reviews_total, -1) DESC,
                 toLower(game.name), game.appid
        LIMIT $limit
        OPTIONAL MATCH (game)-[:HAS_GENRE]->(genre:Genre)
        WITH game, genre ORDER BY genre.name
        RETURN game.appid AS appid, game.name AS name, game.price AS price,
               game.pct_pos_total AS rating, game.num_reviews_total AS reviews,
               toString(game.release_date) AS release_date,
               collect(genre.name) AS genres
        ORDER BY coalesce(reviews, -1) DESC, toLower(name), appid
        """,
        name=name.strip(), genre=genre, max_price=max_price,
        min_rating=min_rating, limit=limit, 
        min_date=min_date, min_reviews=min_reviews, 
        excluded_tags=EXCLUDED_TAGS,
    )
    return result.data()


def get_recommendation_data(tx, appid, genre=None, max_price=None, min_rating=None, min_date=None, min_reviews=None):
    """Fetch the selected game and every eligible game sharing a scored attribute."""
    if max_price is not None and (not math.isfinite(max_price) or max_price < 0):
        raise ValueError("Maximum price must be finite and nonnegative")
    if min_rating is not None and not 0 <= min_rating <= 100:
        raise ValueError("Minimum rating must be between 0 and 100")
    if min_date is not None and not isinstance(min_date, datetime.date):
        raise ValueError("Minimum date must be a date object")
    if min_reviews is not None and (not isinstance(min_reviews, int) or min_reviews < 0):
        raise ValueError("Minimum reviews must be a nonnegative integer")
    source = tx.run(
        """
        MATCH (game:Game {appid: $appid})
        WHERE NOT EXISTS {
            MATCH (game)-[:HAS_TAG]->(tag:Tag) WHERE tag.name IN $excluded_tags
        }
        RETURN game.appid AS appid, game.name AS name,
               [(game)-[:HAS_TAG]->(tag:Tag) | tag.name] AS tags,
               [(game)-[:HAS_GENRE]->(genre:Genre) | genre.name] AS genres,
               [(game)-[:DEVELOPED_BY]->(developer:Developer) | developer.name] AS developers
        """,
        appid=appid, excluded_tags=EXCLUDED_TAGS,
    ).single()
    if source is None:
        raise ValueError("The selected game is unavailable or excluded by the content filter")
    candidates = tx.run(
        """
        MATCH (source:Game {appid: $appid})
              -[:HAS_TAG|HAS_GENRE|DEVELOPED_BY]->(attribute)
              <-[:HAS_TAG|HAS_GENRE|DEVELOPED_BY]-(game:Game)
        WHERE game.appid <> $appid
          AND NOT EXISTS {
              MATCH (game)-[:HAS_TAG]->(tag:Tag) WHERE tag.name IN $excluded_tags
          }
          AND ($genre IS NULL OR EXISTS {
              MATCH (game)-[:HAS_GENRE]->(:Genre {name: $genre})
          })
          AND ($max_price IS NULL OR game.price <= $max_price)
          AND ($min_rating IS NULL OR game.pct_pos_total >= $min_rating)
          AND ($min_date IS NULL OR game.release_date >= date($min_date))
          AND ($min_reviews IS NULL OR game.num_reviews_total >= $min_reviews)
        WITH DISTINCT game
        RETURN game.appid AS appid, game.name AS name, game.price AS price,
               game.pct_pos_total AS rating, game.num_reviews_total AS reviews,
               game.release_date AS release_date,
               [(game)-[:HAS_TAG]->(tag:Tag) | tag.name] AS tags,
               [(game)-[:HAS_GENRE]->(genre:Genre) | genre.name] AS genres,
               [(game)-[:DEVELOPED_BY]->(developer:Developer) | developer.name] AS developers
        """,
        appid=appid, genre=genre, max_price=max_price, min_rating=min_rating,
        min_date=min_date, min_reviews=min_reviews, excluded_tags=EXCLUDED_TAGS,
    ).data()
    return dict(source), candidates


def get_shared_connections(tx, source_appid, recommended_appids):
    """Get real Neo4j edges to attributes shared by source and recommended games.

    Attributes shared only among recommended games are deliberately excluded.
    Publisher relationships are included in the graph, but publishers do not
    contribute to the current recommendation score.
    """
    if not recommended_appids:
        return []
    return tx.run(
        """
        MATCH (source:Game {appid: $source_appid})
        MATCH (recommended:Game)
        WHERE recommended.appid IN $recommended_appids
        MATCH (source)-[source_edge:HAS_TAG|HAS_GENRE|DEVELOPED_BY|PUBLISHED_BY]->(attribute)
              <-[recommended_edge:HAS_TAG|HAS_GENRE|DEVELOPED_BY|PUBLISHED_BY]-(recommended)
        WHERE type(source_edge) = type(recommended_edge)
        RETURN DISTINCT
               recommended.appid AS recommended_appid,
               type(source_edge) AS relationship_type,
               attribute.name AS attribute_name
        ORDER BY recommended_appid, relationship_type, attribute_name
        """,
        source_appid=source_appid,
        recommended_appids=recommended_appids,
    ).data()


def load_games(source: Path) -> list[dict]:
    """Read the prepared file before writing any batches to the database."""
    games = []
    seen = set()
    required = {
        "appid", "name", "release_date", "price", "positive", "negative",
        "pct_pos_total", "num_reviews_total", "genres", "tags", "developers",
        "publishers",
    }
    with source.open(encoding="utf-8") as stream:
        for line_number, line in enumerate(stream, start=1):
            try:
                game = json.loads(line)
                if not isinstance(game, dict) or not required.issubset(game):
                    raise ValueError("expected a complete preprocessed game record")
                appid = game["appid"]
                if type(appid) is not int or appid <= 0 or appid in seen:
                    raise ValueError("game IDs must be positive, unique integers")
                if not isinstance(game["tags"], dict) or any(
                    not isinstance(game[field], list)
                    for field in ["genres", "developers", "publishers"]
                ):
                    raise ValueError("expected parsed attribute lists and a tag dictionary")
                seen.add(appid)
                games.append(game)
            except ValueError as exc:
                raise ValueError(f"{source}, line {line_number}: {exc}") from exc
    if not games:
        raise ValueError(f"{source} contains no games; run preprocessing first")
    return games


def create_constraints(session):
    # Labels and property names are fixed here, never taken from input data.
    for label, key in [
        ("Game", "appid"), ("Genre", "name"), ("Tag", "name"),
        ("Developer", "name"), ("Publisher", "name"),
    ]:
        session.run(
            f"CREATE CONSTRAINT {label.lower()}_{key}_unique IF NOT EXISTS "
            f"FOR (node:{label}) REQUIRE node.{key} IS UNIQUE"
        ).consume()


def import_batch(tx, games):
    """Update games and their attribute relationships in one transaction."""
    tx.run(IMPORT_QUERY, games=games).consume()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", nargs="?", type=Path, default=Path("data/processed/games.jsonl"))
    args = parser.parse_args()
    games = load_games(args.source)
    with connect() as driver:
        driver.verify_connectivity()
        with driver.session(database=os.environ["NEO4J_DATABASE"]) as session:
            create_constraints(session)
            for start in range(0, len(games), 500):
                batch = games[start:start + 500]
                session.execute_write(import_batch, batch)
                print(f"Imported {start + len(batch):,}/{len(games):,} games", flush=True)
            count = session.run("MATCH (game:Game) RETURN count(game) AS count").single()["count"]
            print(f"Import complete. Database contains {count:,} Game nodes.")


if __name__ == "__main__":
    main()
