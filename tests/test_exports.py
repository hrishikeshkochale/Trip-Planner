import json

from trip_planner import exports


def test_markdown_has_every_section_and_plain_hyphens(demo_plan):
    md = exports.markdown(demo_plan)
    for heading in ["# Trip to Paris", "## Budget", "## Flights", "## Hotel", "## Day by day",
                    "## More to see", "## Getting around", "## Restaurants", "## Sources"]:
        assert heading in md, heading
    assert "Demo mode" in md and "Eiffel Tower" in md
    assert "\u2013" not in md and "\u2014" not in md


def test_json_round_trips(demo_plan):
    data = json.loads(exports.to_json(demo_plan))
    assert data["hotel"]["name"] == "Demo Suites Opera"
    assert data["budget"]["fits"] is True and len(data["days"]) == 6


def test_ics_is_valid_icalendar(demo_plan):
    text = exports.ics(demo_plan)
    lines = text.split("\r\n")
    assert lines[0] == "BEGIN:VCALENDAR" and lines[-2] == "END:VCALENDAR" and lines[-1] == ""
    assert text.count("BEGIN:VEVENT") == text.count("END:VEVENT") == 2 + sum(len(d.stops) for d in demo_plan.days)
    assert all(len(line.encode()) <= 75 for line in lines)
    assert "DTSTART;TZID=America/New_York:20261214T210000" in text  # outbound in origin time
    assert "DTEND;TZID=Europe/Paris:20261215T102000" in text  # lands in Paris time
    unfolded = text.replace("\r\n ", "")
    assert "SUMMARY:Eiffel Tower" in unfolded
