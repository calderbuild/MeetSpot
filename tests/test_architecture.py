"""Dependency contracts shared by the HTTP and recommendation entry points."""

import ast
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_application_has_no_http_package_dependency():
    sources = list((ROOT / "app").rglob("*.py"))
    assert (ROOT / "app/tool/meetspot_recommender.py") in sources
    violations = []
    for path in sources:
        for node in ast.walk(ast.parse(path.read_bytes())):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                names = [node.module or ""]
            else:
                continue
            if any(name.split(".")[0] == "api" for name in names):
                violations.append(f"{path.relative_to(ROOT)}:{node.lineno}")
    assert not violations, violations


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
