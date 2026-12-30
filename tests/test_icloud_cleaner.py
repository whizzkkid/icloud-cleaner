# -*- coding: utf-8 -*-
"""가짜 iCloud 폴더를 만들어 놓고 스캔·분류·실행을 검사한다.

    python3 -m unittest discover -s tests -v

표준 라이브러리만 쓰며 Linux 와 macOS 양쪽에서 돈다.
macOS 에서만 의미가 있는 검사는 자동으로 건너뛴다.
"""

import csv
import io
import os
import plistlib
import shutil
import subprocess
import sys
import tempfile
import time
import unicodedata
import unittest
from contextlib import redirect_stdout
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import icloud_cleaner as ic  # noqa: E402

DAY = 86400
MB = 10**6


def make(root, rel, size=0, days_old=0, data=None):
    """root 아래에 파일을 만들고 날짜를 days_old 일 전으로 돌린다."""
    path = os.path.join(root, *rel.split("/"))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        if data is not None:
            fh.write(data)
        elif size:
            # 파일마다 내용이 달라야 우연히 '중복'으로 잡히지 않는다.
            seed = (rel.encode("utf-8") + b"|") * 8
            fh.write((seed * (size // len(seed) + 1))[:size])
    age(path, days_old)
    return path


def age(path, days_old):
    t = time.time() - days_old * DAY
    os.utime(path, (t, t))


def make_stub(folder, name, size, days_old=0, **extra):
    """구형 macOS 의 '.이름.icloud' 자리표시 파일을 만든다."""
    path = os.path.join(folder, ".%s.icloud" % os.path.basename(name))
    os.makedirs(folder, exist_ok=True)
    with open(path, "wb") as fh:
        plistlib.dump(dict({"NSURLNameKey": name, "NSURLFileSizeKey": size}, **extra), fh, fmt=plistlib.FMT_BINARY)
    age(path, days_old)
    return path


def files_under(path):
    return sorted(os.path.join(d, f) for d, _, fs in os.walk(path) for f in fs)


def age_tree(path, days_old):
    for dirpath, dirnames, filenames in os.walk(path, topdown=False):
        for name in filenames + dirnames:
            age(os.path.join(dirpath, name), days_old)
    age(path, days_old)


class TreeCase(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="icloud-cleaner-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.root = os.path.join(self.tmp, "Drive")
        self.out = os.path.join(self.tmp, "out")
        os.makedirs(self.root)

    def scan(self, **kw):
        opts = ic.Options(root=self.root, **kw)
        result, cands, now = ic.prepare(opts)
        return opts, result, cands

    def by_cat(self, cands):
        found = {}
        for it in cands:
            found.setdefault(it.category, []).append(it.rel)
        return {k: sorted(v) for k, v in found.items()}

    def run_cli(self, *argv):
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = ic.main(list(argv))
        return code, buf.getvalue()


class HelperTests(unittest.TestCase):
    def test_sizes(self):
        self.assertEqual(ic.parse_size("10GB"), 10 * 10**9)
        self.assertEqual(ic.parse_size("1.5g"), 1500 * MB)
        self.assertEqual(ic.parse_size("500 mb"), 500 * MB)
        self.assertEqual(ic.parse_size("100b"), 100)
        self.assertEqual(ic.parse_size("7", default_unit="g"), 7 * 10**9)
        with self.assertRaises(ValueError):
            ic.parse_size("7")
        with self.assertRaises(ValueError):
            ic.parse_size("많이")
        self.assertEqual(ic.fmt_size(999), "999 B")
        self.assertEqual(ic.fmt_size(1500 * MB), "1.5 GB")

    def test_width_and_clip(self):
        self.assertEqual(ic.text_width("한글ab"), 6)
        nfd = unicodedata.normalize("NFD", "한글")
        self.assertEqual(ic.text_width(ic.nfc(nfd)), 4)
        self.assertEqual(ic.clip("abcdefghij", 5), "abcd…")
        self.assertEqual(ic.clip("abcdefghij", 5, tail=True), "…ghij")
        self.assertLessEqual(ic.text_width(ic.clip("가나다라마바사", 7)), 7)
        self.assertEqual(ic.pad("가", 4), "가  ")

    def test_names(self):
        self.assertEqual(ic.ext_of("a.TAR.GZ"), "tar.gz")
        self.assertEqual(ic.ext_of(".gitignore"), "")
        self.assertTrue(ic.is_unsynced_name("big.nosync"))
        self.assertTrue(ic.is_unsynced_name(".DS_Store"))
        self.assertFalse(ic.is_unsynced_name("report.pdf"))
        self.assertTrue(ic.is_junk_file("~$report.docx"))
        self.assertTrue(ic.is_junk_file("movie.mp4.crdownload"))
        self.assertFalse(ic.is_junk_file("thesis.pdf"))
        self.assertEqual(ic.app_label("iCloud~md~obsidian"), "obsidian")
        self.assertEqual(ic.parse_picks("1, 3-5 9 x", 6), [0, 2, 3, 4])

    def test_age_text(self):
        now = 1_000_000_000
        self.assertEqual(ic.fmt_age(now - 3 * DAY, now), "3일")
        self.assertEqual(ic.fmt_age(now - 100 * DAY, now), "3개월")
        self.assertEqual(ic.fmt_age(now - 800 * DAY, now), "2년 2개월")


class ClassifyTests(TreeCase):
    def test_categories(self):
        r = self.root
        make(r, "Documents/오래된 보고서.pdf", 3 * MB, 900)
        make(r, "Documents/최근 메모.pdf", 3 * MB, 5)
        make(r, "Documents/작은 옛날 파일.txt", 2000, 900)  # 너무 작아서 후보 아님
        make(r, "Downloads/Zoom.dmg", 5 * MB, 200)
        make(r, "Downloads/Fresh.dmg", 5 * MB, 3)  # 최근 설치 파일은 그대로
        make(r, "Downloads/영화.mp4.crdownload", 4 * MB, 10)
        make(r, "Downloads/지금받는중.crdownload", 4 * MB, 0)  # 받는 중일 수 있음
        make(r, "Desktop/스크린샷 2024-01-02 오후 3.04.05.png", 300_000, 200)
        make(r, "Desktop/Screenshot 2026-12-01 at 1.00.00 PM.png", 300_000, 10)
        make(r, "web/package.json", 100, 5)
        make(r, "web/src/index.js", 2000, 5)
        make(r, "web/node_modules/lib/big.js", 2 * MB, 400)
        make(r, "__MACOSX/._x", 10, 50)
        age_tree(os.path.join(r, "__MACOSX"), 50)
        make(r, "ignored.nosync/huge.bin", 9 * MB, 900)
        make(r, "cache.tmp", 9 * MB, 900)

        opts, result, cands = self.scan()
        cats = self.by_cat(cands)
        self.assertEqual(cats.get("old"), ["Documents/오래된 보고서.pdf"])
        self.assertEqual(cats.get("installer"), ["Downloads/Zoom.dmg"])
        self.assertEqual(cats.get("junk"), ["Downloads/영화.mp4.crdownload", "__MACOSX"])
        self.assertEqual(cats.get("screenshot"), ["Desktop/스크린샷 2024-01-02 오후 3.04.05.png"])
        self.assertEqual(cats.get("devcache"), ["web/node_modules"])
        self.assertEqual(result.unsynced, 2)
        self.assertFalse(any("nosync" in i.rel or i.rel.endswith(".tmp") for i in result.items))
        # 안전한 분류가 먼저 온다
        order = [c.category for c in cands]
        self.assertEqual(order, sorted(order, key=ic.CATEGORY_ORDER.get))

    def test_nfd_korean_names(self):
        nfd = unicodedata.normalize("NFD", "스크린샷 2023-05-01 오전 9.00.00.png")
        make(self.root, nfd, 200_000, 300)
        _, _, cands = self.scan()
        self.assertEqual(len(cands), 1)
        self.assertEqual(cands[0].category, "screenshot")
        self.assertEqual(cands[0].rel, unicodedata.normalize("NFC", nfd))
        self.assertTrue(os.path.exists(cands[0].path))

    def test_active_project_protects_old_files(self):
        r = self.root
        make(r, "papers/tro/main.tex", 5000, 3)
        make(r, "papers/tro/refs.bib", 5000, 3)
        make(r, "papers/tro/figures/old-plot.pdf", 4 * MB, 900)  # 낱개로 보면 오래됨
        make(r, "papers/icra2021/main.tex", 5000, 1500)
        make(r, "papers/icra2021/refs.bib", 5000, 1500)
        make(r, "papers/icra2021/figures/plot.pdf", 4 * MB, 1500)
        age_tree(os.path.join(r, "papers/icra2021"), 1500)

        _, result, cands = self.scan()
        rels = [c.rel for c in cands]
        self.assertEqual(rels, ["papers/icra2021"])
        self.assertEqual(cands[0].unit, "project")
        self.assertTrue(cands[0].is_dir)
        self.assertEqual(cands[0].nfiles, 3)
        self.assertIn("프로젝트", cands[0].reason)

    def test_toplevel_folders_are_never_projects(self):
        r = self.root
        make(r, "Documents/Makefile", 100, 2)
        make(r, "Documents/옛날 영상.mov", 5 * MB, 900)
        _, _, cands = self.scan()
        self.assertEqual([c.rel for c in cands], ["Documents/옛날 영상.mov"])

    def test_duplicates_keep_one(self):
        r = self.root
        blob = os.urandom(2 * MB)
        make(r, "사진/여행.jpg", data=blob, days_old=20)
        make(r, "사진/여행 복사본.jpg", data=blob, days_old=20)
        make(r, "backup/deep/여행.jpg", data=blob, days_old=20)
        make(r, "사진/다른것.jpg", data=os.urandom(2 * MB), days_old=20)
        _, _, cands = self.scan()
        dups = sorted(c.rel for c in cands if c.category == "duplicate")
        self.assertEqual(dups, ["backup/deep/여행.jpg", "사진/여행 복사본.jpg"])
        self.assertIn("사진/여행.jpg", cands[0].reason)

    def test_keeper_is_not_offered_as_old(self):
        r = self.root
        blob = os.urandom(2 * MB)
        make(r, "a/video.mov", data=blob, days_old=900)
        make(r, "a/video copy.mov", data=blob, days_old=900)
        _, _, cands = self.scan()
        self.assertEqual([(c.category, c.rel) for c in cands], [("duplicate", "a/video copy.mov")])

    def test_cloud_only_files_are_never_read(self):
        r = self.root
        blob = os.urandom(2 * MB)
        cloud = make(r, "a/big.mov", data=blob, days_old=30)
        make(r, "b/big.mov", data=blob, days_old=30)

        real_open = open

        def guarded_open(path, *a, **kw):
            if os.path.abspath(str(path)) == cloud:
                raise AssertionError("클라우드에만 있는 파일을 읽으려 했다 (다운로드 유발)")
            return real_open(path, *a, **kw)

        def fake_dataless(st):
            return st.st_ino == os.stat(cloud).st_ino

        with mock.patch.object(ic, "is_dataless", fake_dataless), mock.patch("builtins.open", guarded_open):
            _, result, cands = self.scan()
        self.assertEqual([c for c in cands if c.category == "duplicate"], [])
        self.assertEqual(len(result.maybe_dups), 1)
        item = [i for i in result.items if i.path == cloud][0]
        self.assertFalse(item.local)
        self.assertEqual(result.usage[("drive", "Drive")][2], 2 * MB)  # 로컬에 있는 양

    def test_last_used_xattr_counts_as_use(self):
        make(self.root, "doc.pdf", 2 * MB, 900)
        recently = time.time() - 2 * DAY
        with mock.patch.object(ic, "read_last_used_xattr", lambda p: recently):
            _, _, cands = self.scan()
        self.assertEqual(cands, [])

    def test_exclude(self):
        r = self.root
        make(r, "keep/old.mov", 3 * MB, 900)
        make(r, "other/old.mov", 3 * MB, 900)
        make(r, "other/slides.key", 3 * MB, 900)
        _, _, cands = self.scan(exclude=["keep", "*.key"])
        self.assertEqual([c.rel for c in cands], ["other/old.mov"])

    def test_trash_and_symlinks(self):
        r = self.root
        make(r, ".Trash/버린 파일.zip", 2 * MB, 3)
        make(r, ".Trash/folder/x.bin", 1 * MB, 3)
        make(r, "real/old.mov", 3 * MB, 900)
        outside = make(self.tmp, "outside/secret.mov", 3 * MB, 900)
        os.symlink(outside, os.path.join(r, "link.mov"))
        os.symlink(os.path.dirname(outside), os.path.join(r, "linkdir"))
        _, result, cands = self.scan()
        cats = self.by_cat(cands)
        self.assertEqual(cats["trash"], ["folder", "버린 파일.zip"])
        self.assertEqual(cats["old"], ["real/old.mov"])
        self.assertFalse(any("secret" in i.path for i in result.items))

    def test_legacy_icloud_stub(self):
        import plistlib

        path = os.path.join(self.root, ".옛날 영상.mov.icloud")
        with open(path, "wb") as fh:
            plistlib.dump({"NSURLNameKey": "옛날 영상.mov", "NSURLFileSizeKey": 7 * MB}, fh, fmt=plistlib.FMT_BINARY)
        age(path, 900)
        _, _, cands = self.scan()
        self.assertEqual(len(cands), 1)
        self.assertEqual((cands[0].rel, cands[0].size, cands[0].local), ("옛날 영상.mov", 7 * MB, False))
        self.assertTrue(cands[0].legacy_stub)

    def test_preselect(self):
        r = self.root
        make(r, "Downloads/a.dmg", 5 * MB, 200)
        make(r, "x/old1.mov", 8 * MB, 900)
        make(r, "x/old2.mov", 6 * MB, 500)
        make(r, "x/old3.mov", 2 * MB, 400)
        _, _, cands = self.scan(no_group=True)
        ic.preselect(cands, None)
        self.assertEqual([c.rel for c in cands if c.selected], ["Downloads/a.dmg"])
        ic.preselect(cands, 12 * MB)  # 설치 파일 5 + 가장 값어치 큰 old1 8 = 13
        self.assertEqual([c.rel for c in cands if c.selected], ["Downloads/a.dmg", "x/old1.mov"])
        cands[0].shared = True
        ic.preselect(cands, 12 * MB)
        self.assertEqual([c.rel for c in cands if c.selected], ["x/old1.mov", "x/old2.mov"])


class FolderGroupTests(TreeCase):
    def build(self):
        r = self.root
        for n in range(40):  # 하나하나는 너무 작아서 파일 단위로는 후보가 못 된다
            make(r, "보관/2019 자료/메모 %02d.txt" % n, 50_000, 1500)
        make(r, "보관/2019 자료/영상/발표.mov", 5 * MB, 1500)
        make(r, "보관/2019 자료/설치/tool.dmg", 4 * MB, 1500)
        make(r, "보관/요즘/정리중.txt", 1000, 3)
        make(r, "혼자/하나뿐.mov", 3 * MB, 1500)
        return os.path.join(r, "보관", "2019 자료")

    def test_whole_old_folder_becomes_one_candidate(self):
        folder = self.build()
        _, result, cands = self.scan()
        got = {c.rel: c for c in cands}
        # '보관' 은 최근 파일이 있어 묶이지 않고, 그 아래의 통째로 오래된 폴더만 묶인다.
        # 파일이 하나뿐인 폴더는 묶지 않고 그 파일을 그대로 보여 준다.
        self.assertEqual(sorted(got), ["보관/2019 자료", "혼자/하나뿐.mov"])
        item = got["보관/2019 자료"]
        self.assertEqual((item.unit, item.category, item.nfiles), ("folder", "old", 42))
        self.assertEqual(item.size, 40 * 50_000 + 9 * MB)
        self.assertEqual(item.path, folder)

    def test_no_group_lists_files(self):
        self.build()
        _, _, cands = self.scan(no_group=True)
        self.assertEqual(sorted(c.rel for c in cands),
                         ["보관/2019 자료/설치/tool.dmg", "보관/2019 자료/영상/발표.mov", "혼자/하나뿐.mov"])

    def test_recent_file_or_exclude_blocks_grouping(self):
        folder = self.build()
        make(self.root, "보관/2019 자료/새 파일.txt", 10, 1)
        _, _, cands = self.scan()
        self.assertNotIn("보관/2019 자료", [c.rel for c in cands])
        os.remove(os.path.join(folder, "새 파일.txt"))
        age(folder, 1500)
        _, _, cands = self.scan(exclude=["보관/2019 자료/영상"])
        self.assertNotIn("보관/2019 자료", [c.rel for c in cands])
        self.assertNotIn("보관/2019 자료/영상/발표.mov", [c.rel for c in cands])

    def test_folder_can_be_deleted_through_plan(self):
        folder = self.build()
        opts, result, cands = self.scan()
        ic.preselect(cands, 1000 * MB)
        plan = os.path.join(self.out, "plan.csv")
        ic.write_plan(plan, cands)
        code, text = self.run_cli("apply", plan, "--root", self.root, "--out-dir", self.out,
                                  "--action", "delete", "--yes")
        self.assertEqual(code, 0, text)
        self.assertFalse(os.path.exists(folder))
        self.assertTrue(os.path.exists(os.path.join(self.root, "보관", "요즘", "정리중.txt")))

    def test_folder_changed_after_scan_is_skipped(self):
        folder = self.build()
        opts, result, cands = self.scan()
        item = [c for c in cands if c.unit == "folder"][0]
        make(self.root, "보관/2019 자료/방금 넣은 파일.txt", 10, 0)
        outcomes = ic.execute([item], "delete", result.base, result.roots, opts)
        self.assertFalse(outcomes[0].ok)
        self.assertTrue(os.path.isdir(folder))

    def test_local_only_content_blocks_whole_folder(self):
        # .nosync 는 사용자가 일부러 이 Mac 에만 둔 것이다. 폴더를 통째로 지우면 함께 사라지므로
        # 그런 폴더는 통째 후보로 내지 않는다.
        folder = self.build()
        make(self.root, "보관/2019 자료/영상/raw.nosync/원본.mov", 50 * MB, 1500)
        age_tree(folder, 1500)
        _, _, cands = self.scan()
        rels = [c.rel for c in cands]
        self.assertNotIn("보관/2019 자료", rels)
        self.assertNotIn("보관/2019 자료/영상", rels)
        self.assertIn("보관/2019 자료/영상/발표.mov", rels)  # 파일 단위로는 여전히 후보

    def test_local_only_content_blocks_project_and_bundle(self):
        r = self.root
        make(r, "proj/package.json", 100, 900)
        make(r, "proj/src/big.js", 3 * MB, 900)
        make(r, "proj/data.nosync/model.bin", 9 * MB, 900)
        make(r, "Lib.photoslibrary/a.jpg", 3 * MB, 900)
        make(r, "Lib.photoslibrary/cache.nosync/b.jpg", 3 * MB, 900)
        make(r, "Other.photoslibrary/a.jpg", 3 * MB, 900)
        make(r, "최근.txt", 10, 1)
        for name in ("proj", "Lib.photoslibrary", "Other.photoslibrary"):
            age_tree(os.path.join(r, name), 900)
        _, _, cands = self.scan()
        self.assertEqual([c.rel for c in cands], ["Other.photoslibrary"])

    @unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0, "root 는 권한 제한을 받지 않음")
    def test_unreadable_subfolder_blocks_whole_folder(self):
        folder = self.build()
        locked = os.path.join(folder, "잠긴 폴더")
        make(self.root, "보관/2019 자료/잠긴 폴더/최근 파일.txt", 10, 1)
        age(locked, 1500)
        age(folder, 1500)
        os.chmod(locked, 0)
        self.addCleanup(os.chmod, locked, 0o755)
        _, result, cands = self.scan()
        self.assertTrue(result.errors)
        self.assertNotIn("보관/2019 자료", [c.rel for c in cands])

    def test_expand(self):
        self.build()
        opts, result, cands = self.scan()
        folder = [c for c in cands if c.unit == "folder"][0]
        children = ic.expand_folder(folder, result, opts, time.time())
        # 바로 아래 폴더 둘만 기준 크기를 넘는다 (작은 메모 40개는 빠짐)
        self.assertEqual(sorted(c.rel for c in children), ["보관/2019 자료/설치", "보관/2019 자료/영상"])

    def test_wizard_expand_then_pick(self):
        folder = self.build()
        answers = iter([
            "",        # 목표 없음
            "e", "1",  # 첫 번째(폴더) 펼치기
            "p", "1",  # 펼친 것 중 가장 큰 것(영상 폴더)만
            "3", "delete",
        ])
        with mock.patch.object(ic.sys.stdin, "isatty", lambda: True), \
                mock.patch("builtins.input", lambda prompt="": next(answers)):
            code, text = self.run_cli("clean", "--root", self.root, "--out-dir", self.out)
        self.assertEqual(code, 0, text)
        self.assertFalse(os.path.exists(os.path.join(folder, "영상")))
        self.assertTrue(os.path.exists(os.path.join(folder, "설치", "tool.dmg")))
        self.assertTrue(os.path.exists(os.path.join(folder, "메모 00.txt")))


class SharedTests(TreeCase):
    def test_shared_marking(self):
        r = self.root
        make(r, "team/doc.mov", 3 * MB, 900)          # 공유 폴더 안의 파일
        make(r, "team/other.mov", 3 * MB, 100)
        make(r, "mine/a.mov", 3 * MB, 900)
        make(r, "box/inner/b.mov", 3 * MB, 900)        # 안쪽에 공유 폴더가 든, 통째로 오래된 폴더
        make(r, "box/c.mov", 3 * MB, 900)
        shared = {os.path.join(r, "team"), os.path.join(r, "box", "inner")}
        with mock.patch.object(ic, "IS_MAC", True), \
                mock.patch.object(ic, "find_flagged_paths", lambda roots: shared):
            _, _, cands = self.scan()
        flags = {c.rel: c.shared for c in cands}
        self.assertEqual(flags, {"team/doc.mov": True, "mine/a.mov": False, "box": True})
        ic.preselect(cands, 1000 * MB)
        self.assertEqual([c.rel for c in cands if c.selected], ["mine/a.mov"])

    def test_unknown_when_query_fails(self):
        make(self.root, "mine/a.mov", 3 * MB, 900)
        with mock.patch.object(ic, "IS_MAC", True), \
                mock.patch.object(ic, "find_flagged_paths", lambda roots: None):
            _, _, cands = self.scan()
            code, text = self.run_cli("scan", "--root", self.root, "--no-plan")
        self.assertIsNone(cands[0].shared)
        self.assertIn("공유 여부를 확인하지 못했습니다", text)


class ExecuteTests(TreeCase):
    def setUp(self):
        super().setUp()
        r = self.root
        self.old = make(r, "docs/옛날.mov", 3 * MB, 900)
        self.dmg = make(r, "Downloads/app.dmg", 4 * MB, 300)
        self.keep = make(r, "docs/최근.pdf", 3 * MB, 2)
        make(r, ".Trash/gone.zip", 2 * MB, 1)

    def plan(self, free=None):
        opts, result, cands = self.scan()
        ic.preselect(cands, free)
        path = os.path.join(self.out, "plan.csv")
        ic.write_plan(path, cands)
        return path, opts, result, cands

    def test_scan_changes_nothing(self):
        before = sorted(os.listdir(os.path.join(self.root, "docs")))
        code, text = self.run_cli("scan", "--root", self.root, "--out-dir", self.out, "--free", "5MB")
        self.assertEqual(code, 0)
        self.assertEqual(before, sorted(os.listdir(os.path.join(self.root, "docs"))))
        self.assertIn("정리 후보", text)
        self.assertIn("목표", text)
        plans = [n for n in os.listdir(self.out) if n.startswith("plan-")]
        self.assertEqual(len(plans), 1)

    def test_plan_roundtrip(self):
        path, _, _, cands = self.plan(free=100 * MB)
        chosen = ic.read_plan(path)
        self.assertEqual(sorted(i.path for i in chosen), sorted(c.path for c in cands))
        self.assertEqual({i.size for i in chosen}, {2 * MB, 3 * MB, 4 * MB})
        with open(path, "rb") as fh:
            self.assertEqual(fh.read(3), b"\xef\xbb\xbf")  # Excel 용 BOM

    def test_plan_saved_as_cp949_by_excel(self):
        path, _, _, _ = self.plan(free=100 * MB)
        with open(path, encoding="utf-8-sig") as fh:
            text = fh.read()
        with open(path, "w", encoding="cp949", newline="") as fh:
            fh.write(text)
        self.assertEqual(len(ic.read_plan(path)), 3)

    def test_delete_via_apply(self):
        path, _, _, _ = self.plan(free=100 * MB)
        code, text = self.run_cli("apply", path, "--root", self.root, "--out-dir", self.out,
                                  "--action", "delete", "--yes")
        self.assertEqual(code, 0, text)
        self.assertFalse(os.path.exists(self.old))
        self.assertFalse(os.path.exists(self.dmg))
        self.assertFalse(os.path.exists(os.path.join(self.root, ".Trash/gone.zip")))
        self.assertTrue(os.path.exists(self.keep))
        self.assertTrue(os.path.isdir(os.path.join(self.root, ".Trash")))
        logs = os.listdir(os.path.join(self.out, "logs"))
        self.assertEqual(len(logs), 1)

    def test_dry_run(self):
        path, _, _, _ = self.plan(free=100 * MB)
        code, text = self.run_cli("apply", path, "--root", self.root, "--out-dir", self.out,
                                  "--action", "delete", "--dry-run")
        self.assertEqual(code, 0)
        self.assertIn("미리보기", text)
        self.assertTrue(os.path.exists(self.old))
        self.assertFalse(os.path.exists(os.path.join(self.out, "logs")))

    def test_only_selected_rows_are_touched(self):
        path, _, _, _ = self.plan()  # 목표 없음 → 안전 등급만 선택 (old 는 제외)
        self.run_cli("apply", path, "--root", self.root, "--out-dir", self.out, "--action", "delete", "--yes")
        self.assertTrue(os.path.exists(self.old))
        self.assertFalse(os.path.exists(self.dmg))

    def test_archive_copies_then_removes(self):
        path, _, _, _ = self.plan(free=100 * MB)
        dest = os.path.join(self.tmp, "external")
        code, text = self.run_cli("apply", path, "--root", self.root, "--out-dir", self.out,
                                  "--action", "archive", "--archive-dir", dest, "--yes")
        self.assertEqual(code, 0, text)
        self.assertFalse(os.path.exists(self.old))
        copies = []
        for dirpath, _, files in os.walk(dest):
            copies += [os.path.join(dirpath, f) for f in files]
        names = sorted(os.path.basename(c) for c in copies)
        self.assertEqual(names, ["app.dmg", "gone.zip", "옛날.mov"])
        self.assertEqual(sum(os.path.getsize(c) for c in copies), 9 * MB)

    def test_archive_failure_keeps_original(self):
        _, opts, result, cands = self.plan(free=100 * MB)
        item = [c for c in cands if c.path == self.old][0]

        def broken_copy(src, dst):
            with open(dst, "wb") as fh:
                fh.write(b"half")
            raise OSError("디스크 가득")

        dest = os.path.join(self.tmp, "external")
        with mock.patch.object(ic, "_copy_item", broken_copy):
            outcomes = ic.execute([item], "archive", result.base, result.roots, opts, archive_dir=dest)
        self.assertFalse(outcomes[0].ok)
        self.assertTrue(os.path.exists(self.old))
        leftovers = [f for _, _, files in os.walk(dest) for f in files]
        self.assertEqual(leftovers, [])

    def test_archive_dir_inside_icloud_is_refused(self):
        path, _, _, _ = self.plan(free=100 * MB)
        code, _ = self.run_cli("apply", path, "--root", self.root, "--out-dir", self.out, "--action", "archive",
                               "--archive-dir", os.path.join(self.root, "docs", "archive"), "--yes")
        self.assertEqual(code, 1)
        self.assertTrue(os.path.exists(self.old))

    def test_changed_file_is_skipped(self):
        path, _, _, _ = self.plan(free=100 * MB)
        with open(self.old, "ab") as fh:
            fh.write(b"new content")
        code, text = self.run_cli("apply", path, "--root", self.root, "--out-dir", self.out,
                                  "--action", "delete", "--yes")
        self.assertEqual(code, 2)
        self.assertTrue(os.path.exists(self.old))
        self.assertIn("바뀜", text)
        self.assertFalse(os.path.exists(self.dmg))

    def test_touched_file_is_skipped(self):
        path, _, _, _ = self.plan(free=100 * MB)
        age(self.old, 0)  # 크기는 같지만 방금 수정됨
        self.run_cli("apply", path, "--root", self.root, "--out-dir", self.out, "--action", "delete", "--yes")
        self.assertTrue(os.path.exists(self.old))

    def test_paths_outside_root_are_refused(self):
        outside = make(self.tmp, "elsewhere/important.mov", 1 * MB, 900)
        sneaky = os.path.join(self.root, "docs", "..", "..", "elsewhere", "important.mov")
        link = os.path.join(self.root, "docs", "link.mov")
        os.symlink(outside, link)
        linkdir = os.path.join(self.root, "docs", "linkdir")
        os.symlink(os.path.dirname(outside), linkdir)
        opts = ic.Options(root=self.root)
        base, roots = ic.discover_roots(self.root)
        victims = [outside, sneaky, link, os.path.join(linkdir, "important.mov"),
                   self.root, os.path.join(self.root, ".Trash"), "relative/path.mov"]
        entries = [ic.Item(path=p, container="", rel="x", size=-1, mtime=-1, last_used=0) for p in victims]
        outcomes = ic.execute(entries, "delete", base, roots, opts)
        self.assertEqual([o.ok for o in outcomes], [False] * len(victims))
        # 크기가 달라서가 아니라 경로 때문에 거절된 것이어야 한다
        self.assertFalse([o.message for o in outcomes if "scan" in o.message])
        self.assertTrue(os.path.exists(outside))
        self.assertTrue(os.path.isdir(os.path.join(self.root, ".Trash")))
        self.assertTrue(os.path.exists(self.keep))

    def test_tricky_path_spellings_are_refused(self):
        # plan 파일을 손으로 고치다 생길 수 있는 경로들. 어느 것도 상위 폴더를 지워서는 안 된다.
        base, roots = ic.discover_roots(self.root)
        docs = os.path.join(self.root, "docs")
        victims = [
            self.root + os.sep,                      # 루트 + 슬래시
            os.path.join(docs, ".."),                # 루트를 가리킴
            os.path.join(docs, "."),
            os.path.join(docs, "..", ".Trash"),
            os.path.join(self.root, ".Trash") + os.sep,
            self.root + "2",                         # 이름이 루트로 시작하는 옆 폴더
        ]
        os.makedirs(self.root + "2")
        entries = [ic.Item(path=p, container="", rel="x", size=-1, mtime=-1, last_used=0) for p in victims]
        outcomes = ic.execute(entries, "delete", base, roots, ic.Options(root=self.root))
        self.assertEqual([o.ok for o in outcomes], [False] * len(victims), [o.message for o in outcomes])
        self.assertFalse([o.message for o in outcomes if "scan" in o.message])
        self.assertTrue(os.path.exists(self.keep))
        self.assertTrue(os.path.isdir(os.path.join(self.root, ".Trash")))
        self.assertTrue(os.path.isdir(self.root + "2"))

    def test_trailing_slash_on_a_real_item_still_works(self):
        base, roots = ic.discover_roots(self.root)
        folder = os.path.join(self.root, "임시폴더")
        inner = make(self.root, "임시폴더/a.bin", 10, 1)
        entry = ic.Item(path=folder + os.sep, container="", rel="x", size=10,
                        mtime=os.path.getmtime(inner), last_used=0)
        outcomes = ic.execute([entry], "delete", base, roots, ic.Options(root=self.root))
        self.assertTrue(outcomes[0].ok, outcomes[0].message)
        self.assertFalse(os.path.exists(folder))

    def test_standard_folders_are_protected(self):
        base = os.path.join(self.tmp, "Mobile Documents")
        drive = os.path.join(base, ic.CLOUD_DOCS)
        make(drive, "Documents/a.txt", 10, 1)
        make(base, "iCloud~md~obsidian/Documents/note.md", 10, 1)
        with mock.patch.object(ic, "MOBILE_DOCS", base):
            base_, roots = ic.discover_roots(None)
            self.assertEqual([(r.label, r.kind) for r in roots],
                             [("iCloud Drive", "drive"), ("앱: obsidian", "app")])
            victims = [os.path.join(drive, "Documents"), drive, os.path.join(base, "iCloud~md~obsidian")]
            entries = [ic.Item(path=p, container="", rel="x", size=-1, mtime=-1, last_used=0) for p in victims]
            outcomes = ic.execute(entries, "delete", base_, roots, ic.Options())
        self.assertEqual([o.ok for o in outcomes], [False, False, False])
        self.assertFalse([o.message for o in outcomes if "scan" in o.message])
        self.assertTrue(os.path.exists(os.path.join(drive, "Documents/a.txt")))

    def test_shared_items_need_explicit_flag(self):
        _, opts, result, cands = self.plan(free=100 * MB)
        item = [c for c in cands if c.path == self.old][0]
        item.shared = True
        outcomes = ic.execute([item], "delete", result.base, result.roots, opts)
        self.assertFalse(outcomes[0].ok)
        self.assertTrue(os.path.exists(self.old))
        outcomes = ic.execute([item], "delete", result.base, result.roots, opts, include_shared=True)
        self.assertTrue(outcomes[0].ok)
        self.assertFalse(os.path.exists(self.old))

    def test_trash_goes_through_finder(self):
        _, opts, result, cands = self.plan(free=100 * MB)
        seen = []

        def fake_finder(paths):
            seen.extend(paths)
            os.remove(paths[0])  # 첫 항목만 성공한 척
            return {p: "Finder 오류 (-1)" for p in paths[1:]}

        with mock.patch.object(ic, "finder_trash", fake_finder):
            outcomes = ic.execute(cands, "trash", result.base, result.roots, opts)
        by_path = {o.path: o for o in outcomes}
        # 이미 휴지통에 있던 것은 Finder 를 거치지 않고 완전히 삭제된다
        gone = os.path.join(self.root, ".Trash", "gone.zip")
        self.assertNotIn(gone, seen)
        self.assertEqual((by_path[gone].action, by_path[gone].ok), ("delete", True))
        self.assertEqual(len(seen), 2)
        self.assertEqual(sorted(o.ok for o in outcomes if o.action == "trash"), [False, True])

    def test_project_with_cache_can_be_removed_together(self):
        r = self.root
        make(r, "old-site/package.json", 100, 900)
        make(r, "old-site/index.js", 2 * MB, 900)
        make(r, "old-site/node_modules/dep/index.js", 3 * MB, 900)
        age_tree(os.path.join(r, "old-site"), 900)
        path, opts, result, cands = self.plan(free=1000 * MB)
        rels = {c.rel: c for c in cands}
        self.assertEqual(rels["old-site"].size, 2 * MB + 100)  # 캐시는 따로 센다
        self.assertEqual(rels["old-site/node_modules"].category, "devcache")
        code, text = self.run_cli("apply", path, "--root", self.root, "--out-dir", self.out,
                                  "--action", "delete", "--yes")
        self.assertEqual(code, 0, text)
        self.assertFalse(os.path.exists(os.path.join(r, "old-site")))

    def test_guide_and_default_command(self):
        code, text = self.run_cli("guide")
        self.assertEqual(code, 0)
        self.assertIn("사진", text)
        code, text = self.run_cli("--root", self.root, "--out-dir", self.out, "--no-plan")
        self.assertEqual(code, 0)
        self.assertIn("분석 결과", text)

    def test_missing_root_is_a_clean_error(self):
        code, _ = self.run_cli("scan", "--root", os.path.join(self.tmp, "nope"))
        self.assertEqual(code, 1)


class SafetyTests(TreeCase):
    """스캔과 실행 사이에 생긴 변화, 폴더를 통째로 다룰 때 생길 수 있는 사고를 막는지 검사한다."""

    def old_folder(self):
        r = self.root
        make(r, "보관/2019/a.mov", 3 * MB, 1500)
        make(r, "보관/2019/b.mov", 3 * MB, 1500)
        make(r, "보관/요즘.txt", 10, 1)
        return os.path.join(r, "보관", "2019")

    def folder_item(self, **kw):
        opts, result, cands = self.scan(**kw)
        return opts, result, [c for c in cands if c.rel == "보관/2019"][0]

    def write_plan(self, cands, target=None):
        ic.preselect(cands, target)
        path = os.path.join(self.out, "plan.csv")
        ic.write_plan(path, cands)
        return path

    def apply(self, plan, action="delete", *extra):
        return self.run_cli("apply", plan, "--root", self.root, "--out-dir", self.out,
                            "--action", action, "--yes", *extra)

    # ── 폴더를 통째로 다룰 때

    def test_archive_refuses_folder_holding_a_placeholder(self):
        # 자리표시 파일만 복사하고 원본을 지우면 실제 내용은 어디에도 남지 않는다.
        folder = self.old_folder()
        stub = make_stub(folder, "큰 영상.mov", 700 * MB, 1500)
        age(folder, 1500)
        opts, result, item = self.folder_item()
        self.assertEqual(item.size, 706 * MB)
        dest = os.path.join(self.tmp, "external")
        outcomes = ic.execute([item], "archive", result.base, result.roots, opts, archive_dir=dest)
        self.assertFalse(outcomes[0].ok)
        self.assertIn(".icloud", outcomes[0].message)
        self.assertTrue(os.path.exists(stub))
        self.assertEqual(len(files_under(folder)), 3)
        self.assertEqual(files_under(dest), [])

    def test_exclude_reaches_inside_projects(self):
        r = self.root
        make(r, "talks/icra/main.tex", 5000, 1500)
        make(r, "talks/icra/refs.bib", 5000, 1500)
        make(r, "talks/icra/keep/slides.key", 4 * MB, 1500)
        make(r, "talks/other/video.mov", 4 * MB, 1500)
        make(r, "talks/other/video2.mov", 4 * MB, 1500)
        make(r, "최근.txt", 10, 1)
        age_tree(os.path.join(r, "talks"), 1500)
        _, _, cands = self.scan()
        self.assertEqual([c.rel for c in cands], ["talks"])
        for pattern in ("*.key", "talks/icra/keep", "keep", "talks/icra/keep/slides.key"):
            _, _, cands = self.scan(exclude=[pattern])
            self.assertEqual([c.rel for c in cands], ["talks/other"], pattern)

    def test_exclude_reaches_extracted_cache_folders(self):
        r = self.root
        make(r, "site/package.json", 100, 5)
        make(r, "site/node_modules/dep/index.js", 3 * MB, 400)
        _, _, cands = self.scan()
        self.assertEqual([c.rel for c in cands], ["site/node_modules"])
        for pattern in ("node_modules", "site/node_modules", "dep"):
            _, _, cands = self.scan(exclude=[pattern])
            self.assertEqual(cands, [], pattern)

    def test_tmp_content_blocks_whole_folder(self):
        # 'tmp' 와 '*.tmp' 는 iCloud 에 올라가지 않는다. 이 Mac 에만 있으니 폴더째 지우면 함께 사라진다.
        folder = self.old_folder()
        make(self.root, "보관/2019/tmp/작업중.docx", 2 * MB, 0)
        age(folder, 1500)
        _, _, cands = self.scan()
        rels = [c.rel for c in cands]
        self.assertNotIn("보관/2019", rels)
        self.assertIn("보관/2019/a.mov", rels)

    def test_tmp_inside_dev_cache_does_not_block(self):
        r = self.root
        make(r, "site/package.json", 100, 5)
        make(r, "site/node_modules/dep/index.js", 3 * MB, 400)
        make(r, "site/node_modules/dep/tmp/scratch.js", 1000, 400)
        opts, result, cands = self.scan()
        self.assertEqual([c.rel for c in cands], ["site/node_modules"])
        outcomes = ic.execute(cands, "delete", result.base, result.roots, opts)
        self.assertTrue(outcomes[0].ok, outcomes[0].message)

    def test_local_only_content_added_after_scan_blocks_removal(self):
        folder = self.old_folder()
        opts, result, item = self.folder_item()
        # 크기와 수정 시각 검사로는 보이지 않는 변화다 (iCloud 에 올라가지 않는 항목은 세지 않으므로).
        make(self.root, "보관/2019/data.nosync/원본.bin", 100, 1500)
        outcomes = ic.execute([item], "delete", result.base, result.roots, opts)
        self.assertFalse(outcomes[0].ok)
        self.assertIn("nosync", outcomes[0].message)
        self.assertTrue(os.path.isdir(folder))

    # ── 중복 파일

    def dup_pair(self):
        blob = os.urandom(2 * MB)
        keep = make(self.root, "사진/여행.jpg", data=blob, days_old=20)
        dup = make(self.root, "사진/여행 복사본.jpg", data=blob, days_old=20)
        return keep, dup

    def test_duplicate_goes_only_while_original_is_intact(self):
        keep, dup = self.dup_pair()
        _, _, cands = self.scan()
        plan = self.write_plan(cands)
        chosen = ic.read_plan(plan)
        self.assertEqual([(i.path, i.keeper_path, i.keeper_size) for i in chosen], [(dup, keep, 2 * MB)])

        with open(keep, "ab") as fh:
            fh.write(b"edited after the scan")
        code, text = self.apply(plan)
        self.assertEqual(code, 2)
        self.assertIn("원본", text)
        self.assertTrue(os.path.exists(dup))

        os.remove(keep)
        code, text = self.apply(plan)
        self.assertEqual(code, 2)
        self.assertTrue(os.path.exists(dup))  # 마지막 남은 사본은 지우지 않는다

    def test_duplicate_is_removed_when_original_is_unchanged(self):
        keep, dup = self.dup_pair()
        _, _, cands = self.scan()
        code, text = self.apply(self.write_plan(cands))
        self.assertEqual(code, 0, text)
        self.assertFalse(os.path.exists(dup))
        self.assertTrue(os.path.exists(keep))

    def test_duplicate_and_its_original_never_both_go(self):
        keep, dup = self.dup_pair()
        opts, result, cands = self.scan()
        original = [i for i in result.items if i.path == keep][0]
        outcomes = ic.execute([cands[0], original], "delete", result.base, result.roots, opts)
        self.assertEqual(sorted(o.ok for o in outcomes), [False, True])
        self.assertEqual([os.path.exists(keep), os.path.exists(dup)], [False, True])

    def test_duplicate_without_original_info_is_refused(self):
        keep, dup = self.dup_pair()
        opts, result, cands = self.scan()
        cands[0].keeper_path = ""
        outcomes = ic.execute(cands, "delete", result.base, result.roots, opts)
        self.assertFalse(outcomes[0].ok)
        self.assertTrue(os.path.exists(dup))

    # ── plan 파일

    def test_plan_keeps_spaces_at_the_ends_of_names(self):
        plain = make(self.root, "docs/report.mov", 3 * MB, 900)
        spaced = make(self.root, "docs/report.mov ", 3 * MB, 900)
        when = time.time() - 900 * DAY
        for path in (plain, spaced):
            os.utime(path, (when, when))
        _, _, cands = self.scan(no_group=True)
        for c in cands:
            c.selected = c.path == spaced
        plan = os.path.join(self.out, "plan.csv")
        ic.write_plan(plan, cands)
        code, text = self.apply(plan)
        self.assertEqual(code, 0, text)
        self.assertEqual([os.path.exists(plain), os.path.exists(spaced)], [True, False])

    def edit_plan(self, plan, change):
        with open(plan, encoding="utf-8-sig", newline="") as fh:
            rows = list(csv.DictReader(fh))
        for row in rows:
            change(row)
        with open(plan, "w", encoding="utf-8-sig", newline="") as fh:
            writer = csv.DictWriter(fh, fieldnames=list(rows[0]))
            writer.writeheader()
            writer.writerows(rows)

    def test_plan_rows_with_mangled_numbers_are_not_applied(self):
        old = make(self.root, "docs/옛날.mov", 3 * MB, 900)
        # 표 프로그램이 숫자 칸을 바꿔 저장한 경우. 값을 읽을 수 없으면 '바뀌었는지' 확인할 수 없으니 지우지 않는다.
        for bad, why in (("3,000,000", "bytes"), ("", "bytes"), ("nan", "bytes"), ("-1", "bytes"),
                         ("2.9E+06", "바뀜")):  # 읽히기는 하지만 실제 크기와 다른 값
            _, _, cands = self.scan()
            plan = self.write_plan(cands, 100 * MB)
            self.edit_plan(plan, lambda row: row.update({"bytes": bad}))
            code, text = self.apply(plan)
            self.assertEqual(code, 2, bad)
            self.assertIn(why, text, bad)
            self.assertTrue(os.path.exists(old), bad)

    def test_plan_category_text_cannot_force_permanent_delete(self):
        # '분류' 칸을 trash 로 고쳐도, 실제로 휴지통 안에 있지 않은 것은 휴지통으로 '옮길' 뿐이다.
        old = make(self.root, "docs/옛날.mov", 3 * MB, 900)
        make(self.root, ".Trash/gone.zip", 2 * MB, 1)
        opts, result, cands = self.scan()
        item = [c for c in cands if c.path == old][0]
        item.category = "trash"
        seen = []

        def fake_finder(paths):
            seen.extend(paths)
            return {p: "시험" for p in paths}

        with mock.patch.object(ic, "finder_trash", fake_finder):
            outcomes = ic.execute([item], "trash", result.base, result.roots, opts)
        self.assertEqual(seen, [old])
        self.assertEqual(outcomes[0].action, "trash")
        self.assertTrue(os.path.exists(old))

    def test_unreadable_plan_files_are_clean_errors(self):
        os.makedirs(self.out)
        plan = os.path.join(self.out, "plan.csv")
        samples = [
            b"\xff\xfe" + "선택\t경로\nx\t/tmp/a\n".encode("utf-16-le"),  # Excel '유니코드 텍스트'
            b"a,b\n1,2\n",          # 다른 CSV
            b"\x00\x00\x00",
            b"",
            "선택,경로\nx,\"끝나지 않는 따옴표\n".encode("utf-8") * 3,
        ]
        for data in samples:
            with open(plan, "wb") as fh:
                fh.write(data)
            code, _ = self.apply(plan)
            self.assertIn(code, (0, 1, 2), data[:20])  # 오류 메시지나 건너뜀으로 끝난다. 예외로 죽지 않는다
        self.assertEqual(self.run_cli("apply", os.path.join(self.out, "없는 파일.csv"), "--yes")[0], 1)

    def test_plan_with_broken_filename_bytes_still_roundtrips(self):
        if sys.platform == "darwin":
            self.skipTest("APFS 는 UTF-8 이 아닌 이름을 받지 않는다")
        raw = os.path.join(os.fsencode(self.root), b"docs", b"caf\xe9 \xed\x95\x9c\xea\xb8\x80.mov")
        os.makedirs(os.path.dirname(raw))
        with open(raw, "wb") as fh:
            fh.write(b"x" * (3 * MB))
        os.utime(raw, (time.time() - 900 * DAY,) * 2)
        _, _, cands = self.scan()
        code, text = self.apply(self.write_plan(cands, 100 * MB))
        self.assertEqual(code, 0, text)
        self.assertFalse(os.path.exists(raw))

    @unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0, "root 는 권한 제한을 받지 않음")
    def test_unwritable_out_dir_stops_before_anything_is_removed(self):
        old = make(self.root, "docs/옛날.mov", 3 * MB, 900)
        _, _, cands = self.scan()
        plan = self.write_plan(cands, 100 * MB)
        locked = os.path.join(self.tmp, "locked")
        os.makedirs(locked)
        os.chmod(locked, 0o500)
        self.addCleanup(os.chmod, locked, 0o700)
        code, _ = self.run_cli("apply", plan, "--root", self.root, "--out-dir", os.path.join(locked, "out"),
                               "--action", "delete", "--yes")
        self.assertEqual(code, 1)
        self.assertTrue(os.path.exists(old))
        code, text = self.run_cli("scan", "--root", self.root, "--out-dir", os.path.join(locked, "out"))
        self.assertEqual(code, 0)  # 리포트는 보여 주고, plan 을 못 썼다고 알린다
        self.assertIn("plan 파일을 쓰지 못했습니다", text)

    # ── 자리표시 파일

    def test_placeholder_parsing_is_strict(self):
        folder = os.path.join(self.root, "docs")
        self.assertEqual(ic.parse_icloud_stub(make_stub(folder, "영상.mov", 5)), ("영상.mov", 5))
        for name in ("../../밖으로.mov", "/etc/passwd", "sub/inner.mov", "..", ".", ""):
            self.assertIsNone(ic.parse_icloud_stub(make_stub(folder, name, 5)), name)
        self.assertIsNone(ic.parse_icloud_stub(make_stub(folder, "음수.mov", -5)))
        # 자리표시 파일은 아주 작다. 큰 파일이나 내려받지 않은 파일은 열어 보지 않는다.
        big = make_stub(folder, "큰것.mov", 5, padding=b"x" * 100_000)
        self.assertIsNone(ic.parse_icloud_stub(big))
        small = make_stub(folder, "작은것.mov", 5)
        with mock.patch.object(ic, "is_dataless", lambda st: True), \
                mock.patch("builtins.open", side_effect=AssertionError("열면 다운로드가 시작된다")):
            self.assertIsNone(ic.parse_icloud_stub(small))

    # ── 보관

    def test_archive_reports_the_copy_when_original_cannot_be_removed(self):
        old = make(self.root, "docs/옛날.mov", 3 * MB, 900)
        opts, result, cands = self.scan()
        real_remove = ic._remove

        def stubborn(path):
            if path == old:
                raise PermissionError(1, "Operation not permitted")
            real_remove(path)

        dest = os.path.join(self.tmp, "external")
        with mock.patch.object(ic, "_remove", stubborn):
            outcomes = ic.execute(cands, "archive", result.base, result.roots, opts, archive_dir=dest)
        self.assertFalse(outcomes[0].ok)
        self.assertIn("복사본", outcomes[0].message)
        self.assertEqual(files_under(dest), [outcomes[0].dest])
        self.assertTrue(os.path.exists(old))

    def test_archive_notices_a_file_changed_during_the_copy(self):
        old = make(self.root, "docs/옛날.mov", 3 * MB, 900)
        opts, result, cands = self.scan()
        real_copy = ic._copy_item

        def slow_copy(src, dst):
            real_copy(src, dst)
            with open(src, "ab") as fh:  # 복사가 끝난 직후 원본에 내용이 더해졌다
                fh.write(b"appended while copying")

        dest = os.path.join(self.tmp, "external")
        with mock.patch.object(ic, "_copy_item", slow_copy):
            outcomes = ic.execute(cands, "archive", result.base, result.roots, opts, archive_dir=dest)
        self.assertFalse(outcomes[0].ok)
        self.assertTrue(os.path.exists(old))
        self.assertEqual(files_under(dest), [])

    def test_archive_stays_inside_archive_dir_for_differently_spelled_paths(self):
        old = make(self.root, "docs/옛날.mov", 3 * MB, 900)
        alias = os.path.join(self.tmp, "alias")
        os.symlink(self.root, alias)
        base, roots = ic.discover_roots(self.root)
        entry = ic.Item(path=os.path.join(alias, "docs", "옛날.mov"), container="", rel="x",
                        size=3 * MB, mtime=os.path.getmtime(old), last_used=0)
        dest = os.path.join(self.tmp, "external")
        outcomes = ic.execute([entry], "archive", base, roots, ic.Options(root=self.root), archive_dir=dest)
        self.assertTrue(outcomes[0].ok, outcomes[0].message)
        self.assertEqual(files_under(dest), [os.path.join(dest, "Drive", "docs", "옛날.mov")])
        self.assertFalse(os.path.exists(old))

    def test_project_and_its_cache_archive_as_one_folder(self):
        r = self.root
        make(r, "old-site/package.json", 100, 900)
        make(r, "old-site/index.js", 2 * MB, 900)
        make(r, "old-site/node_modules/dep/index.js", 3 * MB, 900)
        age_tree(os.path.join(r, "old-site"), 900)
        _, _, cands = self.scan()
        self.assertEqual(sorted(c.rel for c in cands), ["old-site", "old-site/node_modules"])
        dest = os.path.join(self.tmp, "external")
        code, text = self.apply(self.write_plan(cands, 1000 * MB), "archive", "--archive-dir", dest)
        self.assertEqual(code, 0, text)
        self.assertFalse(os.path.exists(os.path.join(r, "old-site")))
        stamp = os.path.join(dest, os.listdir(dest)[0], "Drive")
        self.assertEqual(os.listdir(stamp), ["old-site"])  # 'old-site (2)' 로 갈라지지 않는다
        copied = [os.path.relpath(f, stamp) for f in files_under(stamp)]
        self.assertEqual(copied, ["old-site/index.js", "old-site/node_modules/dep/index.js", "old-site/package.json"])
        self.assertIn("5.0 MB", text)  # 프로젝트 2MB + 캐시 3MB 가 한 번씩만 세어진다

    # ── 분류

    def test_disk_image_is_an_installer_only_when_it_was_downloaded(self):
        r = self.root
        make(r, "금고/가족 기록.dmg", 5 * MB, 200)   # 직접 만든 디스크 이미지일 수 있다
        make(r, "금고/tool.pkg", 5 * MB, 200)
        make(r, "Downloads/Zoom.dmg", 5 * MB, 200)
        _, _, cands = self.scan()
        self.assertEqual(sorted(c.rel for c in cands if c.category == "installer"),
                         ["Downloads/Zoom.dmg", "금고/tool.pkg"])
        self.assertNotIn("금고/가족 기록.dmg", [c.rel for c in cands])
        with mock.patch.object(ic, "has_download_mark", lambda path: True):
            _, _, cands = self.scan()
        self.assertIn("금고/가족 기록.dmg", [c.rel for c in cands if c.category == "installer"])

    # ── 데스크탑·문서 폴더가 홈 폴더에 있는 구성

    def home_layout(self):
        home = os.path.join(self.tmp, "home")
        base = os.path.join(home, "Library", "Mobile Documents")
        drive = os.path.join(base, ic.CLOUD_DOCS)
        make(drive, "기타/옛날.mov", 3 * MB, 900)
        make(home, "Documents/오래된 보고서.pdf", 3 * MB, 900)
        make(home, "Documents/최근.pdf", 10, 1)
        make(home, "Desktop/스크린샷 2024-01-02 오후 3.04.05.png", 300_000, 200)
        make(home, "Movies/iCloud 밖.mov", 3 * MB, 900)
        for name in ("Documents", "Desktop"):
            os.symlink(os.path.join(home, name), os.path.join(drive, name))
        os.symlink(os.path.join(home, "Movies"), os.path.join(drive, "Movies"))  # 아무 링크나 따라가지는 않는다
        return home, base

    def test_desktop_and_documents_in_home_folder_are_scanned(self):
        home, base = self.home_layout()
        with mock.patch.object(ic, "HOME", home), mock.patch.object(ic, "MOBILE_DOCS", base):
            opts = ic.Options()
            result, cands, _ = ic.prepare(opts)
            self.assertEqual(sorted(c.rel for c in cands),
                             ["Desktop/스크린샷 2024-01-02 오후 3.04.05.png", "Documents/오래된 보고서.pdf", "기타/옛날.mov"])
            self.assertEqual({c.container for c in cands}, {"iCloud Drive"})
            self.assertEqual(result.usage[("drive", "iCloud Drive")][0], 6 * MB + 300_000 + 10)

            _, excluded, _ = ic.prepare(ic.Options(exclude=["Documents"]))
            self.assertNotIn("Documents/오래된 보고서.pdf", [c.rel for c in excluded])

            # 홈 폴더의 Desktop·Documents 자체와 iCloud 밖의 파일은 지우지 않는다
            victims = [os.path.join(home, "Documents"), os.path.join(home, "Desktop"),
                       os.path.join(home, "Movies", "iCloud 밖.mov"), home]
            entries = [ic.Item(path=p, container="", rel="x", size=-1, mtime=-1, last_used=0) for p in victims]
            outcomes = ic.execute(entries, "delete", result.base, result.roots, opts)
            self.assertEqual([o.ok for o in outcomes], [False] * 4)
            self.assertFalse([o.message for o in outcomes if "scan" in o.message])

            with self.assertRaises(ic.CleanerError):  # 동기화되는 폴더는 보관 장소가 될 수 없다
                ic.check_archive_dir(os.path.join(home, "Documents", "보관"), result.base, result.roots)

            doc = [c for c in cands if c.rel.startswith("Documents/")][0]
            dest = os.path.join(self.tmp, "external")
            outcomes = ic.execute([doc], "archive", result.base, result.roots, opts, archive_dir=dest)
            self.assertTrue(outcomes[0].ok, outcomes[0].message)
            self.assertEqual(files_under(dest), [os.path.join(dest, "iCloud Drive", "Documents", "오래된 보고서.pdf")])
        self.assertTrue(os.path.exists(os.path.join(home, "Documents", "최근.pdf")))
        self.assertTrue(os.path.exists(os.path.join(home, "Movies", "iCloud 밖.mov")))

    def test_real_desktop_folder_inside_drive_is_not_scanned_twice(self):
        home = os.path.join(self.tmp, "home")
        base = os.path.join(home, "Library", "Mobile Documents")
        make(os.path.join(base, ic.CLOUD_DOCS), "Desktop/옛날.mov", 3 * MB, 900)
        make(home, "Desktop/동기화 안 되는 파일.mov", 3 * MB, 900)
        with mock.patch.object(ic, "HOME", home), mock.patch.object(ic, "MOBILE_DOCS", base):
            result, cands, _ = ic.prepare(ic.Options())
        self.assertEqual([c.rel for c in cands], ["Desktop/옛날.mov"])
        self.assertEqual(len(result.roots), 1)


class WizardTests(TreeCase):
    def test_clean_wizard_flow(self):
        r = self.root
        old = make(r, "docs/옛날.mov", 3 * MB, 900)
        dmg = make(r, "Downloads/app.dmg", 4 * MB, 300)
        answers = iter([
            "",        # 목표 없음
            "ㅛ",      # 설치 파일: 전부 (한글 자판 상태의 y)
            "n",       # 오래된 항목: 건너뛰기
            "3",       # 바로 삭제
            "delete",  # 확인
        ])
        with mock.patch.object(ic.sys.stdin, "isatty", lambda: True), \
                mock.patch("builtins.input", lambda prompt="": next(answers)):
            code, text = self.run_cli("clean", "--root", r, "--out-dir", self.out)
        self.assertEqual(code, 0, text)
        self.assertFalse(os.path.exists(dmg))
        self.assertTrue(os.path.exists(old))

    def test_clean_cancel_changes_nothing(self):
        r = self.root
        dmg = make(r, "Downloads/app.dmg", 4 * MB, 300)
        answers = iter(["", "y", "3", "no"])
        with mock.patch.object(ic.sys.stdin, "isatty", lambda: True), \
                mock.patch("builtins.input", lambda prompt="": next(answers)):
            code, text = self.run_cli("clean", "--root", r, "--out-dir", self.out)
        self.assertEqual(code, 0)
        self.assertIn("취소", text)
        self.assertTrue(os.path.exists(dmg))

    def test_clean_stops_when_target_met(self):
        r = self.root
        dmg = make(r, "Downloads/app.dmg", 4 * MB, 300)
        old = make(r, "docs/옛날.mov", 3 * MB, 900)
        answers = iter(["4MB", "y", "3", "delete"])  # 목표 4MB → 설치 파일만으로 달성
        with mock.patch.object(ic.sys.stdin, "isatty", lambda: True), \
                mock.patch("builtins.input", lambda prompt="": next(answers)):
            code, text = self.run_cli("clean", "--root", r, "--out-dir", self.out)
        self.assertEqual(code, 0, text)
        self.assertFalse(os.path.exists(dmg))
        self.assertTrue(os.path.exists(old))
        self.assertIn("목표", text)


@unittest.skipUnless(sys.platform == "darwin", "macOS 에서만")
class MacOnlyTests(TreeCase):
    """실제 macOS 에서만 확인할 수 있는 것들."""

    def test_stat_has_flags_and_birthtime(self):
        st = os.stat(make(self.root, "a.txt", 10))
        self.assertTrue(hasattr(st, "st_flags"))
        self.assertTrue(hasattr(st, "st_birthtime"))
        self.assertFalse(ic.is_dataless(st))

    def test_utime_moves_birthtime_back(self):
        # '오래된 파일' 판정에 생성일도 쓰므로, 과거로 돌린 파일이 실제로 오래돼 보이는지 확인
        make(self.root, "old.mov", 2 * MB, 900)
        _, _, cands = self.scan()
        self.assertEqual([c.category for c in cands], ["old"])

    def test_reads_real_last_used_xattr(self):
        import struct

        path = make(self.root, "doc.pdf", 2 * MB, 900)
        when = int(time.time()) - 3 * DAY
        payload = struct.pack("<qq", when, 0).hex()
        subprocess.run(["xattr", "-wx", "com.apple.lastuseddate#PS", payload, path], check=True)
        self.assertIsNotNone(ic._GETXATTR, "getxattr 를 불러오지 못함")
        self.assertEqual(int(ic.read_last_used_xattr(path)), when)
        _, _, cands = self.scan()
        self.assertEqual(cands, [])  # 3일 전에 열어 본 파일은 후보가 아니다

    def test_shared_query_finds_nothing_in_plain_folder(self):
        make(self.root, "sub/plain.txt", 10)
        found = ic.find_flagged_paths([self.root])
        print("\n  [mac] 공유 항목 조회(일반 폴더):", found, file=sys.stderr)
        self.assertEqual(found, set())  # None(조회 실패)이면 안 된다

    def test_flag_query_mechanism_has_true_positives(self):
        # iCloud 공유 폴더는 여기서 만들 수 없으니, 같은 조회 방식으로 '숨김' 속성을 찾아
        # 폴더 순회 + 속성 읽기가 실제로 동작하는지 확인한다.
        hidden = make(self.root, "sub/.숨김 파일", 10)
        make(self.root, "sub/보이는 파일.txt", 10)
        found = ic.find_flagged_paths([self.root], key="NSURLIsHiddenKey")
        print("\n  [mac] 숨김 속성 조회:", found, file=sys.stderr)
        self.assertEqual(found, {ic.nfc(hidden)})

    def test_flag_query_reports_failure_as_unknown(self):
        self.assertIsNone(ic.find_flagged_paths([os.path.join(self.root, "없는 폴더")]))

    def test_finder_trash_real(self):
        nfd_name = unicodedata.normalize("NFD", "휴지통 시험 '따옴표' & 공백.txt")
        a = make(self.root, nfd_name, 10)
        b = make(self.root, "sub/folder/b.bin", 10)
        d = os.path.join(self.root, "sub")
        failed = ic.finder_trash([a, d])
        print("\n  [mac] Finder 휴지통 결과:", failed or "모두 성공", file=sys.stderr)
        if failed and any("1743" in m or "not allowed" in m.lower() or "not authorized" in m.lower()
                          for m in failed.values()):
            self.skipTest("이 환경에서는 Finder 자동화 권한이 없음: %s" % list(failed.values())[0])
        self.assertEqual(failed, {})
        self.assertFalse(os.path.exists(a))
        self.assertFalse(os.path.exists(b))
        trashed = os.path.join(os.path.expanduser("~/.Trash"), os.path.basename(a))
        if os.path.exists(trashed):
            os.remove(trashed)
        shutil.rmtree(os.path.join(os.path.expanduser("~/.Trash"), "sub"), ignore_errors=True)

    def test_finder_trash_one_request_per_batch(self):
        a = make(self.root, "한꺼번에/a.txt", 10)
        b = make(self.root, "한꺼번에/b.txt", 10)
        missing = os.path.join(self.root, "한꺼번에", "없는 파일.txt")
        del ic.TRASH_MODES[:]
        failed = ic.finder_trash([a, missing, b])
        print("\n  [mac] Finder 휴지통 방식:", ic.TRASH_MODES, "실패:", failed or "없음", file=sys.stderr)
        if failed and any("1743" in m for m in failed.values()):
            self.skipTest("이 환경에서는 Finder 자동화 권한이 없음")
        self.assertEqual(failed, {})
        self.assertEqual([os.path.exists(a), os.path.exists(b)], [False, False])
        for name in ("a.txt", "b.txt"):
            trashed = os.path.join(os.path.expanduser("~/.Trash"), name)
            if os.path.exists(trashed):
                os.remove(trashed)

    def test_download_mark_is_read_from_real_xattr(self):
        plain = make(self.root, "금고/직접 만든 것.dmg", 5 * MB, 200)
        fetched = make(self.root, "금고/내려받은 것.dmg", 5 * MB, 200)
        subprocess.run(["xattr", "-w", "com.apple.quarantine", "0081;00000000;Safari;", fetched], check=True)
        self.assertFalse(ic.has_download_mark(plain))
        self.assertTrue(ic.has_download_mark(fetched))
        _, _, cands = self.scan()
        self.assertEqual([c.rel for c in cands if c.category == "installer"], ["금고/내려받은 것.dmg"])

    def test_archive_keeps_extended_attributes_and_links(self):
        r = self.root
        tagged = make(r, "옛날 자료/태그 붙은 파일.mov", 3 * MB, 900)
        make(r, "옛날 자료/sub/다른 파일.mov", 3 * MB, 900)
        os.symlink("sub/다른 파일.mov", os.path.join(r, "옛날 자료", "바로가기"))
        subprocess.run(["xattr", "-w", "com.example.note", "기억할 것", tagged], check=True)
        age_tree(os.path.join(r, "옛날 자료"), 900)
        make(r, "최근.txt", 10, 1)
        opts, result, cands = self.scan()
        self.assertEqual([c.rel for c in cands], ["옛날 자료"])
        dest = os.path.join(self.tmp, "external")
        outcomes = ic.execute(cands, "archive", result.base, result.roots, opts, archive_dir=dest)
        self.assertTrue(outcomes[0].ok, outcomes[0].message)
        self.assertFalse(os.path.exists(os.path.join(r, "옛날 자료")))
        copy = os.path.join(outcomes[0].dest, "태그 붙은 파일.mov")
        note = subprocess.run(["xattr", "-p", "com.example.note", copy], capture_output=True, text=True)
        print("\n  [mac] 보관 복사본의 확장 속성:", repr(note.stdout.strip()), file=sys.stderr)
        self.assertEqual(note.stdout.strip(), "기억할 것")
        self.assertTrue(os.path.islink(os.path.join(outcomes[0].dest, "바로가기")))
        self.assertEqual(os.path.getsize(os.path.join(outcomes[0].dest, "sub", "다른 파일.mov")), 3 * MB)
        self.assertLess(os.path.getmtime(copy), time.time() - 800 * DAY)  # 날짜도 따라온다

    def test_archive_single_file_with_ditto(self):
        old = make(self.root, "docs/옛날 '따옴표' 영상.mov", 3 * MB, 900)
        opts, result, cands = self.scan()
        dest = os.path.join(self.tmp, "external")
        outcomes = ic.execute(cands, "archive", result.base, result.roots, opts, archive_dir=dest)
        self.assertTrue(outcomes[0].ok, outcomes[0].message)
        self.assertTrue(os.path.isfile(outcomes[0].dest))
        self.assertEqual(os.path.getsize(outcomes[0].dest), 3 * MB)
        self.assertLess(os.path.getmtime(outcomes[0].dest), time.time() - 800 * DAY)  # 날짜도 따라온다
        self.assertFalse(os.path.exists(old))

    def test_quota_does_not_crash(self):
        value = ic.icloud_quota_remaining()
        print("\n  [mac] brctl quota →", value, file=sys.stderr)
        self.assertTrue(value is None or isinstance(value, int))


if __name__ == "__main__":
    unittest.main(verbosity=2)
