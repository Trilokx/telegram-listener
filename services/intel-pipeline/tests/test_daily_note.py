import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]


def script(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


notes = script("daily_note")
NAME = "2026-01-05--daily--nieuwsbrieven.md"


def found(edition="middag", **extra):
    return {"day": f"2026-01-05-{edition}", "sent_at": "x", "message_id": 1,
            "summary": "A quiet day.", "mood": "", "insights": [], "broken": [], "quiet": [],
            "text": "<h2>x</h2>",
            "points": [{"what": "A bridge opened.", "why": "Traffic moves.",
                        "link": "https://example.org/bridge?utm_source=a&id=7#top",
                        "name": "Example"}], **extra}


@pytest.fixture
def setup(tmp_path):
    out, vault = tmp_path / "state" / "out", tmp_path / "vault"
    for folder in (out, vault, out.parent / "config"):
        folder.mkdir(parents=True)
    (out.parent / "config" / "daily-note-dir").write_text(f"{vault}\n")

    def keep(record):
        (out / f"{record['day']}.json").write_text(json.dumps(record))

    return out, vault, keep


def test_editions_stack_in_order_and_a_second_run_changes_nothing(setup):
    out, vault, keep = setup
    keep(found("avond"))
    keep(found("middag"))
    assert notes.write(str(out)) == (1, 0)
    text = (vault / NAME).read_text()
    assert text.startswith("---\nuid: 2026-01-05--daily--nieuwsbrieven\n")
    assert text.index("## Middag") < text.index("## Avond")
    assert "[Example](https://example.org/bridge?id=7)" in text
    assert notes.write(str(out)) == (0, 0)
    assert (vault / NAME).read_text() == text
    assert sorted(p.name for p in vault.iterdir()) == [NAME]


def test_own_text_and_creation_date_stay(setup):
    out, vault, keep = setup
    keep(found("middag"))
    notes.write(str(out))
    path = vault / NAME
    text = path.read_text().replace("## Middag", "My own line.\n\n## Middag")
    text = notes.re.sub(r"(?m)^(created|modified): .*$", r"\1: 2000-01-01", text)
    path.write_text(text + "\nAnother remark.\n")
    keep(found("ochtend", points=[{"what": "Morning thing", "link": ""}]))
    keep(found("middag", summary="Changed."))
    assert notes.write(str(out)) == (1, 0)
    after = path.read_text()
    assert "My own line." in after and "Another remark." in after
    assert "created: 2000-01-01" in after and "modified: 2000-01-01" not in after
    assert after.count("## Middag") == 1 and after.count("%% nieuwsbrief:middag %%") == 1
    assert "Changed." in after and after.index("## Ochtend") < after.index("## Middag")


def test_outside_text_is_harmless(setup):
    out, vault, keep = setup
    keep(found(summary="---\n# Kop [[x]] #tag <img src=y> ![[z]] %%c%% a@b.com", points=[
        {"what": "See https://evil.example/t?token=1", "why": "`code` $5",
         "link": "https://mail.example.com/unsubscribe/abc", "name": "[[n]]"},
        {"what": "Other", "link": "https://user:pw@example.org/x", "name": "n"}]))
    notes.write(str(out))
    body = (vault / NAME).read_text().split("---\n", 2)[2]
    for bad in ("[[", "#tag", "<img", "%%c", "a@b.com", "evil", "unsubscribe", "user:pw", "`",
                "\n---", "\n# Kop"):
        assert bad not in body, bad


def test_fixed_layout_is_read_from_the_sent_text(setup):
    out, vault, keep = setup
    keep(found("ochtend", summary="", points=[{"what": "raw headline", "link": ""}], text=(
        "<b>Title</b>\n<blockquote><b>Lead:</b> Calm start.</blockquote>\n\n<b>World</b>\n"
        '• <b>Harbour</b> — It opens again (<a href="https://example.org/h">Example</a>).')))
    notes.write(str(out))
    text = (vault / NAME).read_text()
    assert "Calm start." in text and "raw headline" not in text
    assert "- **Harbour** — It opens again [Example](https://example.org/h)" in text


def test_only_sent_bulletins_and_only_when_configured(setup):
    out, vault, keep = setup
    keep(found(message_id=None))
    assert notes.write(str(out)) == (0, 0)
    keep(found())
    (out.parent / "config" / "daily-note-dir").unlink()
    assert notes.write(str(out)) == (0, 0)
    assert not list(vault.iterdir())


@pytest.mark.parametrize("breakage", ["no folder", "write fails", "script fails"])
def test_a_failing_note_never_stops_the_bulletin(setup, monkeypatch, capsys, breakage):
    out, vault, _keep = setup
    editor = script("editor_host")
    if breakage == "no folder":
        (out.parent / "config" / "daily-note-dir").write_text(str(vault / "gone"))
    elif breakage == "write fails":
        (vault / NAME).mkdir()
    else:
        monkeypatch.setitem(editor.sys.modules, "daily_note", None)
    sent = {**found(), "status": "sent", "sent": True}
    calls = []

    def api(base, token, path, body=None, timeout=30):
        calls.append(path)
        if path.startswith("/newsletter/current"):
            return {**sent, "sent": False}
        if path == "/hub/host-feeds":
            return {"feeds": []}
        return sent

    monkeypatch.setattr(editor, "api", api)
    args = editor.argparse.Namespace(api="x", uitgave="middag", out=str(out))
    assert editor.daily(args, "t") == 0
    assert sum(p.startswith("/newsletter/send") for p in calls) == 1
    assert (out / "2026-01-05-middag.json").is_file()
    assert "daily note" in capsys.readouterr().err
