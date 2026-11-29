"""Dependency contracts shared by the HTTP and recommendation entry points."""

from graphlib import TopologicalSorter

from tools.architecture_graph import ROOT, module_graph


def test_core_dependencies_are_acyclic_and_point_inward():
    graph = module_graph()
    assert {"app.tool.meetspot_recommender", "app.result_page", "api.index"} <= graph.keys()
    reverse = [
        (source, target)
        for source, targets in graph.items() if source.split(".")[0] == "app"
        for target in targets if target.split(".")[0] == "api"
    ]
    assert not reverse, reverse
    tuple(TopologicalSorter(graph).static_order())


def test_models_register_without_opening_the_database():
    import subprocess
    import sys

    subprocess.run(
        [sys.executable, "-c", """
import sys
from app.models import Base
from sqlalchemy import create_engine, inspect

assert 'app.db.database' not in sys.modules
engine = create_engine('sqlite://')
Base.metadata.create_all(engine)
assert set(inspect(engine).get_table_names()) == {
    'users', 'venue_votes', 'chat_messages', 'gathering_rooms',
    'room_participants', 'payment_orders', 'credit_balances',
    'credit_transactions', 'free_usage_logs',
}
"""],
        cwd=ROOT,
        check=True,
    )


def test_shipped_css_matches_design_tokens(tmp_path):
    from app.design_tokens import generate_design_tokens_css

    generated = tmp_path / "design-tokens.css"
    generate_design_tokens_css(str(generated))
    assert generated.read_bytes() == (ROOT / "static/css/design-tokens.css").read_bytes()


def test_map_clients_load_without_the_recommendation_engine():
    import subprocess
    import sys

    subprocess.run(
        [sys.executable, "-c", """
import sys
from app.tool import google_maps_client, qloo_client
assert 'app.tool.meetspot_recommender' not in sys.modules
from app.tool import CafeRecommender
from app.tool.meetspot_recommender import CafeRecommender as implementation
assert CafeRecommender is implementation
"""],
        cwd=ROOT,
        check=True,
    )


def test_graph_resolves_namespace_packages_relative_imports_and_package_initializers(tmp_path):
    app = tmp_path / "app"
    api = tmp_path / "api"
    app.mkdir()
    api.mkdir()
    (app / "__init__.py").write_text("import api")
    (api / "handler.py").write_text("from . import shared")
    (api / "shared.py").write_text("from app import helper")
    (app / "helper.py").touch()
    graph = module_graph(tmp_path)
    assert graph["app"] == {"api"}
    assert graph["api.handler"] == {"api.shared"}
    assert graph["api.shared"] == {"app.helper"}
