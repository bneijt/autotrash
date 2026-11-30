import datetime
import os
import random
import stat
import sys
import tempfile
from typing import Dict, Optional

import pytest

from autotrash import app

# ------------- mock functions & helpers --------------

mock_free_space_mb = 1000
file_info_map: Dict[str, dict] = {}


class OptionsClass:
    days = 1
    trash_path = None
    max_free = 0
    delete = 0
    min_free = 0
    verbose = True
    quiet = False
    check = False
    dryrun = True
    stat = False
    delete_first: list = []
    version = False
    trash_limit = 0


def mock_get_file_names(trash_info_path):
    keys = list(file_info_map.keys())
    # shuffling the list of files to make sure the order doesn't matter
    random.seed(4)
    random.shuffle(keys)
    return keys


def mock_get_cur_time():
    return datetime.datetime(2000, 12, 25).timestamp()


def mock_get_consumed_size(file_name):
    return file_info_map[file_name]["size"]


def mock_get_trash_info_date(value: str) -> Optional[datetime.datetime]:
    days_old = file_info_map[value]["days_old"]
    if days_old is None:
        # a .trashinfo file that does not parse
        return None
    return datetime.datetime(2000, 12, 25) - datetime.timedelta(days=days_old)


def mock_get_modified_time(path: str) -> datetime.datetime:
    return datetime.datetime(2000, 12, 25) - datetime.timedelta(
        days=file_info_map[path]["modified_days_old"]
    )


def mock_purge(trash_directory, trash_name, dryrun):
    file_info_map[trash_name]["deleted"] = True
    return True


class FsStat:
    f_bsize = 1024
    f_bavail = 1024 * mock_free_space_mb


def mock_get_fs_stat(trash_info_path):
    fs_stat = FsStat()
    return fs_stat


def add_mock_file(name, days_old, size_mb):
    file_info_map[name] = {
        "days_old": days_old,
        "size": size_mb * 1024 * 1024,
        "deleted": False,
    }


def run_end_to_end(options, expected_deleted, unreadable=()):
    file_info_map.clear()

    stats = app.StatsClass()
    os_access = app.OsAccess()
    os_access.get_file_names = mock_get_file_names
    os_access.get_cur_time = mock_get_cur_time
    os_access.get_consumed_size = mock_get_consumed_size
    os_access.get_fs_stat = mock_get_fs_stat
    os_access.get_trash_info_date = mock_get_trash_info_date
    os_access.get_modified_time = mock_get_modified_time
    os_access.purge = mock_purge

    add_mock_file("a", 0, 1)
    add_mock_file("b", 1, 1)
    add_mock_file("c", 1.1, 2)
    add_mock_file("d", 2, 2)
    add_mock_file("e", 2.1, 3)
    add_mock_file("f", 3, 2)
    add_mock_file("g", 3.1, 3)
    for name, modified_days_old in unreadable:
        # a .trashinfo that does not parse, written modified_days_old days ago
        add_mock_file(name, None, 1)
        file_info_map[name]["modified_days_old"] = modified_days_old

    app.process_path("", options, stats, os_access)

    for f in file_info_map:
        if file_info_map[f]["deleted"] is True:
            assert f in expected_deleted
        else:
            assert f not in expected_deleted

    # just to be extra sure
    for f in expected_deleted:
        assert file_info_map[f]["deleted"] is True

    return stats


# -------- "end-to-end" tests ----------


# nothing deleted
def test_nothing_deleted():
    options = OptionsClass()
    options.days = 5
    expected_deleted = []
    run_end_to_end(options, expected_deleted)


# old files deleted
def test_old_files_deleted():
    options = OptionsClass()
    options.days = 1
    expected_deleted = ["d", "e", "f", "g"]
    run_end_to_end(options, expected_deleted)


# files deleted due to --delete
def test_deleted_with_delete():
    options = OptionsClass()
    options.days = 5
    options.delete = 6
    expected_deleted = ["e", "f", "g"]
    run_end_to_end(options, expected_deleted)


# same test with --min-free
def test_deleted_with_min_free():
    options = OptionsClass()
    options.days = 5
    options.min_free = mock_free_space_mb + 6
    expected_deleted = ["e", "f", "g"]
    run_end_to_end(options, expected_deleted)


# test --min-free doesn't delete when there is enough free space
def test_nothing_deleted_with_min_free():
    options = OptionsClass()
    options.days = 5
    options.min_free = mock_free_space_mb - 1
    expected_deleted = []
    run_end_to_end(options, expected_deleted)


# test files deleted due to --trash-limit
def test_deleted_with_trash_limit():
    options = OptionsClass()
    options.days = 5
    options.trash_limit = 4
    expected_deleted = ["d", "e", "f", "g"]
    run_end_to_end(options, expected_deleted)


# test --trash-limit doesn't delete when the trash is not occupied enough
def test_nothing_deleted_with_trash_limit():
    options = OptionsClass()
    options.days = 5
    options.trash_limit = 20
    expected_deleted = []
    run_end_to_end(options, expected_deleted)


# an unreadable .trashinfo ages from when it was written, the rest is processed as usual
def test_unreadable_trash_info_ages_from_when_it_was_written():
    options = OptionsClass()
    options.days = 1
    expected_deleted = ["d", "e", "f", "g", "unreadable-old"]
    stats = run_end_to_end(
        options, expected_deleted, unreadable=[("unreadable-old", 3), ("unreadable-new", 0)]
    )
    assert stats.failures == 0


# same, on a real trash directory: empty .trashinfo files, as left by an interrupted trash-put
def test_unreadable_trash_info_does_not_stop_its_trash_directory(tmp_path, monkeypatch):
    trash = tmp_path / "Trash"
    (trash / "info").mkdir(parents=True)
    (trash / "files").mkdir()
    sixty_days_ago = datetime.datetime.now() - datetime.timedelta(days=60)
    (trash / "info" / "old-file.trashinfo").write_text(
        f"[Trash Info]\nPath=/x/old-file\nDeletionDate={sixty_days_ago:%Y-%m-%dT%H:%M:%S}\n"
    )
    (trash / "files" / "old-file").write_text("data")
    (trash / "info" / "old-half-written.trashinfo").write_text("")
    os.utime(trash / "info" / "old-half-written.trashinfo", (sixty_days_ago.timestamp(),) * 2)
    (trash / "files" / "old-half-written").write_text("x")
    (trash / "info" / "new-half-written.trashinfo").write_text("")
    (trash / "files" / "new-half-written").write_text("x")
    monkeypatch.setattr(sys, "argv", ["autotrash", "--trash-path", str(trash), "-d", "29"])

    assert app.cli() == 0
    assert os.listdir(trash / "info") == ["new-half-written.trashinfo"]
    assert os.listdir(trash / "files") == ["new-half-written"]


# a tree holding a read-only directory, such as a Go module cache, can't be removed without
# changing permissions, which autotrash leaves alone: the tree keeps its .trashinfo instead of
# staying in the trash with nothing naming it, and the exit status is 1
@pytest.mark.skipif(os.geteuid() == 0, reason="root can remove entries of read-only directories")
def test_a_tree_that_cannot_be_removed_keeps_its_trash_info(tmp_path, monkeypatch):
    trash = tmp_path / "Trash"
    (trash / "info").mkdir(parents=True)
    package = trash / "files" / "gomodcache" / "mod" / "pkg"
    package.mkdir(parents=True)
    sixty_days_ago = datetime.datetime.now() - datetime.timedelta(days=60)
    (trash / "info" / "gomodcache.trashinfo").write_text(
        f"[Trash Info]\nPath=/x/gomodcache\nDeletionDate={sixty_days_ago:%Y-%m-%dT%H:%M:%S}\n"
    )
    (package / "a.go").write_text("a")
    os.chmod(package / "a.go", 0o444)
    os.chmod(package, 0o555)
    monkeypatch.setattr(sys, "argv", ["autotrash", "--trash-path", str(trash), "-d", "29"])

    try:
        assert app.cli() == 1
        assert os.listdir(trash / "info") == ["gomodcache.trashinfo"]
        assert os.listdir(package) == ["a.go"]
        assert stat.S_IMODE(os.stat(package).st_mode) == 0o555
        assert stat.S_IMODE(os.stat(package / "a.go").st_mode) == 0o444
    finally:
        os.chmod(package, 0o755)


# an item still there after its removal keeps its .trashinfo, counts as a failure and frees
# nothing toward --delete, so the next oldest item is purged in its place
def test_an_item_left_after_its_removal_keeps_its_trash_info(tmp_path, monkeypatch):
    trash = tmp_path / "Trash"
    (trash / "info").mkdir(parents=True)
    (trash / "files").mkdir()
    for name, days_old in [("stuck", 60), ("old", 30), ("new", 1)]:
        deleted = datetime.datetime.now() - datetime.timedelta(days=days_old)
        (trash / "info" / f"{name}.trashinfo").write_text(
            f"[Trash Info]\nPath=/x/{name}\nDeletionDate={deleted:%Y-%m-%dT%H:%M:%S}\n"
        )
    (trash / "files" / "stuck").mkdir()
    (trash / "files" / "old").write_text("x")
    (trash / "files" / "new").write_text("x")
    # rmtree reports what it can't remove through on_remove_error, then returns
    monkeypatch.setattr(app.shutil, "rmtree", lambda *args, **kwargs: None)

    os_access = app.OsAccess()
    os_access.get_file_names = app.get_file_names
    os_access.get_cur_time = app.get_cur_time
    os_access.get_trash_info_date = app.get_trash_info_date
    os_access.get_modified_time = app.get_modified_time
    os_access.purge = app.purge
    # 1 MiB per item: its file and its .trashinfo
    os_access.get_consumed_size = lambda path: 512 * 1024
    options = OptionsClass()
    options.days = 0
    options.delete = 1
    options.dryrun = False
    stats = app.StatsClass()

    assert app.process_path(str(trash / "info"), options, stats, os_access) == 0
    assert sorted(os.listdir(trash / "info")) == ["new.trashinfo", "stuck.trashinfo"]
    assert sorted(os.listdir(trash / "files")) == ["new", "stuck"]
    assert stats.failures == 1
    assert stats.deleted_files == 1


# -------- original tests ----------


def should_survive_zero_length_config():
    assert app.get_trash_info_date(os.devnull) is None


def should_survive_config_with_zeros():
    (temp_handle, temp_file_path) = tempfile.mkstemp()
    os.close(temp_handle)
    with open(temp_file_path, "wb") as tf:
        print(repr(tf))
        tf.write(b"\0x0\0x0\0x0\0x0")

    try:
        app.get_trash_info_date(temp_file_path) is None
    finally:
        os.unlink(temp_file_path)


def should_read_datetime_for_all_known_formats():
    assert app.read_datetime("2019-10-17T15:33:57") == datetime.datetime(2019, 10, 17, 15, 33, 57)
    assert app.read_datetime("2019-10-17T15:33:57.710Z") == datetime.datetime(
        2019, 10, 17, 15, 33, 57, 710000
    )


def should_format_bytes_nicely():
    assert app.fmt_bytes(10) == "10 bytes"
    assert app.fmt_bytes(1024) == "1.0 KiB"
    assert app.fmt_bytes(1024 * 1024) == "1.0 MiB"
    assert app.fmt_bytes(1024 * 1024 + 512 * 1024) == "1.5 MiB"
