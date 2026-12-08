import json
from pathlib import Path
from types import SimpleNamespace

from trip_planner import cli
from trip_planner.agent import TOOLS, TripAgent

APP = Path(__file__).resolve().parents[1] / "src" / "trip_planner" / "app.py"


class FakeClient:
    """Plays Claude: first asks for a full plan, then answers from the tool result."""

    def __init__(self):
        self.calls = []
        self.messages = SimpleNamespace(create=self.create)

    def create(self, **kw):
        self.calls.append({**kw, "messages": list(kw["messages"])})  # snapshot: the list keeps growing
        if len(self.calls) == 1:
            return SimpleNamespace(stop_reason="tool_use", content=[
                SimpleNamespace(type="text", text="Let me plan that."),
                SimpleNamespace(type="tool_use", id="t1", name="plan_trip", input={
                    "origin": "New York", "destination": "Paris", "start": "2026-12-14", "end": "2026-12-19",
                    "budget": 5200, "interests": ["museums", "landmarks"]})])
        result = json.loads(kw["messages"][-1]["content"][0]["content"])
        hotel = result["hotel"]["name"]
        return SimpleNamespace(stop_reason="end_turn", content=[SimpleNamespace(type="text", text=f"Stay at {hotel} \u2014 enjoy.")])


def test_agent_uses_tools_and_keeps_the_plan(demo):
    client = FakeClient()
    agent = TripAgent(demo, client=client)
    answer = agent.ask("Plan 5 days in Paris from New York in mid December, 5200 dollars for two")
    assert answer == "Stay at Demo Suites Opera - enjoy."  # long dashes are cleaned
    assert agent.plan is not None and agent.log[0][0] == "plan_trip"
    assert client.calls[0]["tools"] == TOOLS and "2026-12-07" in client.calls[0]["system"]
    tool_result = client.calls[1]["messages"][-1]["content"][0]
    assert tool_result["type"] == "tool_result" and '"sample_data": true' in tool_result["content"]


def test_agent_tool_errors_are_returned_not_raised(demo):
    agent = TripAgent(demo, client=FakeClient())
    assert "error" in json.loads(agent.run_tool("find_places", {"destination": "Atlantis"}))
    assert "unknown tool" in agent.run_tool("teleport", {})
    out = json.loads(agent.run_tool("convert_currency", {"amount": 100, "from_currency": "USD", "to_currency": "EUR"}))
    assert out["amount"] == 92.04


def test_cli_plan_writes_all_formats(tmp_path, capsys):
    md, js, ics = tmp_path / "p.md", tmp_path / "p.json", tmp_path / "p.ics"
    code = cli.main(["plan", "--demo", "--from", "New York", "--to", "Paris", "--depart", "2026-12-14",
                     "--return", "2026-12-19", "--budget", "5200", "--md", str(md), "--json", str(js), "--ics", str(ics)])
    assert code == 0
    assert md.read_text().startswith("# Trip to Paris")
    assert json.loads(js.read_text())["flight"]["airlines"] == "Example Air"
    assert ics.read_bytes().startswith(b"BEGIN:VCALENDAR\r\n")
    assert "left after everything" in capsys.readouterr().out


def test_cli_small_commands(capsys):
    assert cli.main(["places", "Kyoto", "--demo", "--limit", "5"]) == 0
    assert "Kiyomizu-dera" in capsys.readouterr().out
    assert cli.main(["convert", "100", "USD", "EUR", "--demo"]) == 0
    assert "92.04 EUR" in capsys.readouterr().out
    assert cli.main(["places", "Atlantis", "--demo"]) == 1
    assert "Error:" in capsys.readouterr().err


def test_cli_split(tmp_path, capsys):
    f = str(tmp_path / "ledger.json")
    assert cli.main(["split", "new", f, "--members", "H,S,A,D"]) == 0
    assert cli.main(["split", "add", f, "H", "400", "Food", "--category", "food"]) == 0
    assert cli.main(["split", "add", f, "S", "100", "Kayak"]) == 0
    out = capsys.readouterr().out
    assert "S pays H 25.00 USD" in out or "pays H" in out


def test_streamlit_app_plans_the_demo_trip():
    from streamlit.testing.v1 import AppTest

    at = AppTest.from_file(str(APP), default_timeout=120)
    at.run()
    assert not at.exception
    assert "Plan a trip to anywhere" in at.title[0].value
    submit = next(b for b in at.button if b.label == "Plan my trip")
    submit.click().run()
    assert not at.exception
    assert "Paris" in at.title[0].value
    assert any("Demo mode" in w.value for w in at.warning)
    labels = [m.label for m in at.metric]
    assert "Estimated total" in labels and "Budget left" in labels
