"""Search Steam games, recommend alternatives, and compare shared graph links."""

import datetime
import logging
import os

import streamlit as st
from neo4j.exceptions import DriverError, Neo4jError
from streamlit_agraph import Config, Edge, Node, agraph

from steam_recommender.graph import (
    connect,
    get_recommendation_data,
    get_shared_connections,
    list_genres,
    search_games,
)
from steam_recommender.recommendations import WEIGHTS, recommend_games


@st.cache_resource
def get_driver():
    return connect()


# Relationship types are the real edges stored in Neo4j.
EDGE_STYLES = {
    "HAS_GENRE": ("Genre", "#14B8A6"),
    "HAS_TAG": ("Tag", "#A78BFA"),
    "DEVELOPED_BY": ("Developer", "#F59E0B"),
    "PUBLISHED_BY": ("Publisher", "#F87171"),
}


def short_label(value, max_length=24):
    """Shorten long labels in the drawing; hover displays full names."""
    return value if len(value) <= max_length else value[: max_length - 1] + "…"


def build_comparison_network(source, compared, connections):
    """Make a fixed, left-to-right view of two games and their shared nodes.

    Every attribute is an actual shared Neo4j node, and both links represent
    actual Game-to-attribute relationships. No Game-to-Game edge is invented.
    """
    source_id = f"game_{source['appid']}"
    compared_id = f"game_{compared['appid']}"

    # The query normally receives just one recommended ID. We filter again
    # here to ensure the graph never contains a different recommendation.
    attributes = {
        (row["relationship_type"], row["attribute_name"])
        for row in connections
        if row.get("recommended_appid") == compared["appid"]
        and row.get("relationship_type") in EDGE_STYLES
        and row.get("attribute_name") is not None
    }
    attributes = sorted(
        attributes,
        key=lambda item: (list(EDGE_STYLES).index(item[0]), item[1].casefold()),
    )

    # Ten or fewer shared attributes fit comfortably in one central column.
    # Larger sets use two central columns to avoid enormous tall graphs.
    columns = 1 if len(attributes) <= 10 else 2
    rows = max(1, (len(attributes) + columns - 1) // columns)
    spacing = 66
    height = max(540, (rows - 1) * spacing + 240)

    nodes = [
        Node(
            id=source_id, label=short_label(source["name"], 28),
            title=f"Selected game: {source['name']}",
            x=-445, y=0, fixed=True, physics=False,
            shape="box", color="#2563EB",
            font={"color": "#FFFFFF", "size": 17}, margin=14,
        ),
        Node(
            id=compared_id, label=short_label(compared["name"], 28),
            title=f"Compared game: {compared['name']}",
            x=445, y=0, fixed=True, physics=False,
            shape="box", color="#16A34A",
            font={"color": "#FFFFFF", "size": 17}, margin=14,
        ),
    ]
    edges = []
    for index, (relationship, name) in enumerate(attributes):
        row = index // columns
        col = index % columns
        x = 0 if columns == 1 else (-135 if col == 0 else 135)
        y = (row - (rows - 1) / 2) * spacing
        attribute_id = f"attribute_{relationship}_{name}"
        kind, edge_color = EDGE_STYLES[relationship]
        nodes.append(
            Node(
                id=attribute_id,
                label=short_label(name, 23),
                title=f"Shared {kind.lower()}: {name}",
                x=x, y=y, fixed=True, physics=False,
                shape="box",
                color={"background": "#273244", "border": edge_color},
                borderWidth=2,
                font={"color": "#F8FAFC", "size": 13},
                margin=9,
            )
        )
        for game_id in (source_id, compared_id):
            edges.append(
                Edge(
                    source=game_id,
                    target=attribute_id,
                    color=edge_color,
                    width=2.1,
                    label="",
                    title=f"{relationship} → {name}",
                    smooth=False,
                )
            )

    return nodes, edges, height, len(attributes)


def show_comparison_graph(source, compared, connections):
    """Render one game pair, a legend, and a separate similarity score."""
    heading, score_column = st.columns([4, 1])
    with heading:
        st.subheader("Shared Game Connections")
        st.caption("Left: selected game  ·  Middle: shared attributes  ·  Right: compared game")
    with score_column:
        st.metric("Similarity score", f"{compared['score']:.1f}/100")

    legend_columns = st.columns(4)
    for column, (relationship, (kind, color)) in zip(legend_columns, EDGE_STYLES.items()):
        with column:
            # Colors come only from our hardcoded constants, not from game data.
            st.markdown(
                f'<span style="color:{color};font-size:22px;font-weight:900">━</span> '
                f'{kind} <small>({relationship})</small>',
                unsafe_allow_html=True,
            )

    nodes, edges, height, shared_count = build_comparison_network(
        source, compared, connections
    )
    if not shared_count:
        st.info("These games have no shared graph attributes to display.")
        return

    config = Config(
        width=1080,
        height=height,
        directed=False,  # No arrowheads: improves readability.
        physics=False,   # Keeps games on opposite sides, attributes in middle.
        hierarchical=False,
    )
    st.markdown(
        """
        <style>
        iframe[title="streamlit_agraph.agraph"] {
            background-color: #f0f2f6;
            border: 1px solid #d9dde5;
            border-radius: 8px;
        }
        </style>
        """,
        unsafe_allow_html=True,
    )
    agraph(nodes=nodes, edges=edges, config=config)
    st.caption(
        f"Showing {shared_count} shared attribute nodes and {len(edges)} actual "
        "Neo4j relationships. Hover over a node for its full name. "
        "Shared publishers appear but do not contribute to similarity scoring."
    )


st.set_page_config(page_title="Steam Game Recommender", page_icon="🎮", layout="wide")
st.title("Steam Game Recommender")
st.write("Find a game you enjoy, then discover similar games with explanations for each match.")

try:
    driver = get_driver()
    with driver.session(database=os.environ["NEO4J_DATABASE"]) as session:
        genres = session.execute_read(list_genres)

    with st.form("game_search"):
        name = st.text_input("Game name", placeholder="Search all games or enter part of a name")
        genre_column, price_column, rating_column = st.columns(3)
        with genre_column:
            genre = st.selectbox("Genre", [None, *genres], format_func=lambda value: value or "All genres")
        with price_column:
            max_price = st.number_input(
                "Maximum price", min_value=0.0, value=None, step=5.0,
                format="%.2f", placeholder="Any price",
                help="Set to 0 for free games. Prices are from the dataset snapshot, not live store prices.",
            )
        with rating_column:
            min_rating = st.number_input(
                "Minimum positive reviews (%)", min_value=0, max_value=100,
                value=None, step=5, placeholder="Any rating",
                help="Setting a minimum excludes games with an unknown rating, including when the minimum is 0%.",
            )
        date_column, reviews_column = st.columns(2)
        with date_column:
            min_date = st.selectbox(
                "Released after", [None, *reversed(range(1980, datetime.date.today().year + 1))],
                help="Only show games released after this year. Unknown release dates are excluded.",
            )
            min_date = datetime.date(min_date, 1, 1) if min_date is not None else None
        with reviews_column:
            min_reviews = st.number_input(
                "Minimum review count", min_value=0, value=None, step=5000,
                placeholder="Any number of reviews",
                help="Only show games with at least this many reviews.",
            )
        st.form_submit_button("Search", type="primary")

    with driver.session(database=os.environ["NEO4J_DATABASE"]) as session:
        games = session.execute_read(
            search_games, name=name, genre=genre, max_price=max_price, min_rating=min_rating, min_date=min_date, min_reviews=min_reviews,
        )
except (DriverError, Neo4jError, OSError, ValueError):
    logging.getLogger(__name__).exception("Could not search the game catalog")
    st.error("Could not load games. Check that Neo4j is running and your .env connection settings are correct.")
    st.stop()

st.subheader("Search results")
if not games:
    st.info("No games match your search. Try a different name or fewer filters.")
else:
    if len(games) > 50:
        st.caption("Showing the first 50 matches, most reviewed first. Narrow your search to see more specific results.")
    else:
        st.caption(f"{len(games)} {'game' if len(games) == 1 else 'games'} found · Most reviewed first")
    rows = [
        {
            "Game": game["name"],
            "Genres": ", ".join(game["genres"]) or "Unknown",
            "Price": "Unknown" if game["price"] is None else ("Free" if game["price"] == 0 else f"{game['price']:.2f}"),
            "Positive reviews": "Unknown" if game["rating"] is None else f"{game['rating']}%",
            "Review count": game["reviews"],
            "Released": game["release_date"],
        }
        for game in games[:50]
    ]
    st.dataframe(rows, hide_index=True, width="stretch")
    st.caption("Prices and reviews reflect the March 2025 dataset. Unknown ratings are not treated as 0%.")

    st.subheader("Similar games")
    game_names = {game["appid"]: game["name"] for game in games[:50]}
    if st.session_state.get("selected_game") not in game_names:
        st.session_state["selected_game"] = None
    selected = st.selectbox(
        "Find games similar to", list(game_names), index=None, key="selected_game",
        placeholder="Choose a game from your search results",
        format_func=lambda appid: f"{game_names[appid]} (App ID {appid})",
    )
    st.caption("Recommendations use your submitted genre, price, and rating filters. The name search only finds the starting game.")

    with st.form("attribute_scores"):
        st.write("Adjust the weights for each attribute:")
        weights = WEIGHTS.copy()
        col1, col2, col3 = st.columns(3)
        with col1:
            weights["tags"] = st.slider("Tags", 0, 100, WEIGHTS["tags"])
        with col2:
            weights["genres"] = st.slider("Genres", 0, 100, WEIGHTS["genres"])
        with col3:
            weights["developers"] = st.slider("Developers", 0, 100, WEIGHTS["developers"])
        st.form_submit_button("Update Weights")
    if sum(weights.values()) == 0:
        st.info("All weights are set to 0. No recommendations can be generated.")

    if selected is not None and any(weight > 0 for weight in (weights["tags"], weights["genres"], weights["developers"])):
        try:
            with st.spinner("Finding similar games…"):
                with driver.session(database=os.environ["NEO4J_DATABASE"]) as session:
                    source, candidates = session.execute_read(
                        get_recommendation_data, selected, genre=genre,
                        max_price=max_price, min_rating=min_rating,
                        min_date=min_date, min_reviews=min_reviews
                    )
                recommendations = recommend_games(source, candidates, weights=weights)

        except (DriverError, Neo4jError, OSError, ValueError):
            logging.getLogger(__name__).exception("Could not load similar games")
            st.error("Could not load recommendations. Check your database connection and search again.")
            st.stop()
        total_weight = sum(weights.values())
        st.caption(f"Similarity: tags up to {weights['tags']*100/total_weight:.1f} points, genres up to {weights['genres']*100/total_weight:.1f}, developers up to {weights['developers']*100/total_weight:.1f}. Scores measure overlap, not the probability you will enjoy a game.")
        if any(not source[field] for field in weights):
            st.info("This game has incomplete attribute data. Missing attributes contribute no similarity points, so scores may be lower.")

        if not recommendations:
            st.info("No similar games match these filters. Try fewer filters or choose another starting game.")
        else:
            st.write(f"Top {min(10, len(recommendations))} matches")
            for rank, game in enumerate(recommendations[:10], start=1):
                with st.expander(f"{rank}. {game['name']} — {game['score']:.1f}/100"):
                    price = "Unknown" if game["price"] is None else ("Free" if game["price"] == 0 else f"{game['price']:.2f}")
                    rating = "Unknown" if game["rating"] is None else f"{game['rating']}%"
                    reviews = "Unknown" if game["reviews"] is None else f"{game['reviews']}"
                    release_date = game["release_date"].strftime("%Y-%m-%d") if game["release_date"] else "Unknown"
                    st.write(f"Price: {price} · Positive reviews: {rating} · Review Count: {reviews} · Released: {release_date}")
                    st.dataframe([
                        {
                            "Attribute": field.capitalize(),
                            "Shared": ", ".join(part["shared"]) or "None",
                            "Shared / combined distinct": f"{len(part['shared'])} / {part['union_count']}",
                            "Points": round(part["points"], 2),
                            "Maximum points": round(weights[field]*100/total_weight, 2),
                        }
                        for field, part in game["breakdown"].items()
                    ], hide_index=True, width="stretch")
                    st.caption("Each contribution is shared ÷ combined distinct attributes × maximum points. An empty attribute set contributes 0. Displayed values are rounded.")

            st.divider()

            # Select any recommendation; initially compare with the top match.
            recommendations_by_id = {
                game["appid"]: game for game in recommendations
            }
            recommended_ids = list(recommendations_by_id)
            if st.session_state.get("compare_game_appid") not in recommendations_by_id:
                st.session_state["compare_game_appid"] = recommended_ids[0]

            comparison_appid = st.selectbox(
                "Compare with",
                options=recommended_ids,
                key="compare_game_appid",
                format_func=lambda appid: (
                    f"{recommendations_by_id[appid]['name']} "
                    f"({recommendations_by_id[appid]['score']:.1f}/100)"
                ),
            )
            compared_game = recommendations_by_id[comparison_appid]

            try:
                with driver.session(database=os.environ["NEO4J_DATABASE"]) as session:
                    shared_connections = session.execute_read(
                        get_shared_connections, selected, [comparison_appid]
                    )
            except (DriverError, Neo4jError, OSError, ValueError):
                logging.getLogger(__name__).exception("Could not load shared graph connections")
                st.error("Could not display the comparison graph. Check your database connection.")
                st.stop()

            show_comparison_graph(source, compared_game, shared_connections)
