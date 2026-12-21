"""The feed: storage adapters, the stop switch and the commands that read and write it."""

from datetime import UTC, datetime

import pytest
from helpers import NOW, MemoryStorage
from pydantic import ValidationError

from factory import cli
from factory.feed import (
    Control,
    Folder,
    compact,
    open_storage,
    publish,
    read_control,
    read_day,
    snapshot,
    write_control,
)
from factory.limits import Limits


def test_a_folder_feed_reads_writes_and_lists(tmp_path):
    feed = Folder(tmp_path / "feed")
    assert feed.read("status.json") is None and feed.keys("") == []
    feed.write("events/2027-01-04/a.jsonl", b"line\n")
    feed.write("status.json", b"{}")
    assert feed.read("status.json") == b"{}"
    assert feed.keys("events/") == ["events/2027-01-04/a.jsonl"]
    assert not list((tmp_path / "feed").rglob(".tmp-*"))
    feed.delete("events/2027-01-04/a.jsonl")
    feed.delete("events/2027-01-04/a.jsonl")  # already gone: nothing happens
    assert feed.keys("events/") == []


def logged(feed: MemoryStorage, day: str, *runs: str) -> None:
    for run in runs:
        feed.write(f"events/{day}/{run}.jsonl", f"{day} {run}\n".encode())


def test_finished_days_are_folded_into_one_file_and_today_is_left_alone():
    feed = MemoryStorage()
    logged(feed, "2027-01-03", "a", "b")
    logged(feed, "2027-01-04", "c")
    assert compact(feed, "2027-01-04") == ["2027-01-03"]
    assert feed.keys("events/") == ["events/2027-01-03.jsonl", "events/2027-01-04/c.jsonl"]
    assert feed.read("events/2027-01-03.jsonl") == b"2027-01-03 a\n2027-01-03 b\n"
    assert compact(feed, "2027-01-04") == []


def test_run_files_left_by_a_failed_delete_are_deleted_not_folded_twice():
    feed = MemoryStorage()
    logged(feed, "2027-01-03", "a", "b")
    feed.write("events/2027-01-03.jsonl", b"2027-01-03 a\n2027-01-03 b\n")
    assert read_day(feed, "2027-01-03") == b"2027-01-03 a\n2027-01-03 b\n"  # no duplicates
    compact(feed, "2027-01-04")
    assert feed.keys("events/") == ["events/2027-01-03.jsonl"]
    assert feed.read("events/2027-01-03.jsonl") == b"2027-01-03 a\n2027-01-03 b\n"


def test_a_long_backlog_is_folded_a_few_days_a_run():
    feed = MemoryStorage()
    for day in range(1, 6):
        logged(feed, f"2027-01-0{day}", "a")
    assert compact(feed, "2027-01-09") == ["2027-01-01", "2027-01-02", "2027-01-03"]
    assert compact(feed, "2027-01-09") == ["2027-01-04", "2027-01-05"]
    assert read_day(feed, "2027-01-05") == b"2027-01-05 a\n"


def test_a_folder_feed_refuses_keys_outside_it(tmp_path):
    with pytest.raises(ValueError, match="leaves the feed folder"):
        Folder(tmp_path / "feed").write("../elsewhere", b"")


def test_no_control_file_means_running_and_a_broken_one_raises():
    feed = MemoryStorage()
    assert read_control(feed) == Control()
    feed.write("control.json", b"not json")
    with pytest.raises(ValidationError):
        read_control(feed)


def test_the_url_picks_the_store(tmp_path):
    assert isinstance(open_storage(str(tmp_path)), Folder)
    for url in ("az://account/feed", ""):
        with pytest.raises(ValueError):
            open_storage(url)


def test_stop_resume_and_status_from_the_command_line(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("FACTORY_FEED", str(tmp_path))
    assert cli.main(["status"]) == 0
    assert "Running.\nThe dispatcher hasn't published a status yet." in capsys.readouterr().out

    assert cli.main(["stop", "--reason", "reviewing costs"]) == 0
    control = read_control(Folder(tmp_path))
    assert control.stopped and control.reason == "reviewing costs" and control.by

    publish(Folder(tmp_path), snapshot([], Limits(), control, datetime.now(UTC)), [], "# Report\n")
    capsys.readouterr()
    assert cli.main(["status"]) == 0
    out = capsys.readouterr().out
    assert "Stopped by" in out and "reviewing costs" in out and "# Report" in out

    assert cli.main(["resume", "--feed", str(tmp_path)]) == 0
    assert not read_control(Folder(tmp_path)).stopped


def test_a_snapshot_counts_spend_and_open_prs_and_keeps_limits():
    status = snapshot([], Limits(max_open_prs=4), write_or_default(), NOW)
    assert (status.open_prs, status.spent_day_usd, status.limits["max_open_prs"]) == (0, 0, 4)
    assert isinstance(status.limits["max_workers"], int)


def write_or_default() -> Control:
    feed = MemoryStorage()
    write_control(feed, Control(stopped=True, by="maintainer", at=NOW))
    return read_control(feed)


def test_a_day_folded_while_it_is_being_read_reads_whole():
    class FoldsWhileListing(MemoryStorage):
        def keys(self, prefix: str) -> list[str]:
            listed = super().keys(prefix)
            if prefix == "events/2027-01-03/":
                compact(self, "2027-01-04")  # the dispatcher, between listing and reading
            return listed

    feed = FoldsWhileListing()
    logged(feed, "2027-01-03", "a", "b", "c")
    assert read_day(feed, "2027-01-03") == b"2027-01-03 a\n2027-01-03 b\n2027-01-03 c\n"
