#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""iCloud 정리 도우미 (icloud-cleaner)

iCloud Drive 를 분석해서 오랫동안 쓰지 않았거나 필요 없는 파일을 찾아 주고,
사용자가 확인한 것만 휴지통으로 옮기거나 / 다른 곳에 보관하거나 / 삭제한다.

- 파이썬 표준 라이브러리만 사용한다 (macOS 기본 python3, 3.9 이상).
- 분석(scan) 단계에서는 아무것도 지우지 않고, 파일 내용을 내려받지도 않는다.
- 실제 정리는 clean(대화형) 또는 apply(plan 파일) 명령에서만 일어난다.

사용법은 README.md 또는 `python3 icloud_cleaner.py --help` 참고.
"""

from __future__ import annotations

import argparse
import csv
import ctypes
import ctypes.util
import datetime as _dt
import fnmatch
import hashlib
import io
import json
import os
import plistlib
import re
import shlex
import shutil
import stat
import struct
import subprocess
import sys
import time
import unicodedata
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional, Sequence, Set, Tuple

VERSION = "0.2.0"

IS_MAC = sys.platform == "darwin"
HOME = os.path.expanduser("~")
MOBILE_DOCS = os.path.join(HOME, "Library", "Mobile Documents")
CLOUD_DOCS = "com~apple~CloudDocs"
DATA_DIR = os.path.join(HOME, "iCloud-Cleaner")

DAY = 86400
SF_DATALESS = 0x40000000  # 내용이 이 Mac 에 없는(클라우드에만 있는) 파일 표시

JUNK_MIN_AGE = 1 * DAY  # 방금 만들어진 임시 파일은 사용 중일 수 있다
INSTALLER_MIN_AGE = 30 * DAY
SCREENSHOT_MAX_DAYS = 90
DEVCACHE_MIN_SIZE = 64 * 1000
TRASH_BATCH = 40


class CleanerError(Exception):
    """사용자에게 그대로 보여 줄 오류."""


# ──────────────────────────────────────────────────────────────────────────
# 표시용 도우미
# ──────────────────────────────────────────────────────────────────────────

_UNITS = (("TB", 10**12), ("GB", 10**9), ("MB", 10**6), ("KB", 10**3))


def fmt_size(n: int) -> str:
    """Finder / 시스템 설정과 같은 10진 단위로 표시한다."""
    n = int(n)
    for unit, factor in _UNITS:
        if n >= factor:
            return "%.1f %s" % (n / factor, unit)
    return "%d B" % n


def parse_size(text: str, default_unit: str = "") -> int:
    """'10GB', '500mb', '1.5g' → 바이트. 단위가 없으면 default_unit 을 쓴다."""
    m = re.fullmatch(r"\s*([0-9]+(?:\.[0-9]+)?)\s*([kmgt]?)(i?b)?\s*", text or "", re.I)
    if not m:
        raise ValueError("크기를 이해하지 못했습니다: %r (예: 500MB, 10GB)" % text)
    unit = m.group(2).lower() or ("b" if m.group(3) else default_unit.lower())
    if not unit:
        raise ValueError("단위를 붙여 주세요: %r (예: 500MB, 10GB)" % text)
    return int(float(m.group(1)) * {"b": 1, "k": 10**3, "m": 10**6, "g": 10**9, "t": 10**12}[unit])


def fmt_date(ts: float) -> str:
    try:
        return _dt.datetime.fromtimestamp(ts).strftime("%Y-%m-%d")
    except (OverflowError, OSError, ValueError):
        return "?"


def fmt_age(ts: float, now: float) -> str:
    days = max(0, int((now - ts) // DAY))
    if days < 31:
        return "%d일" % days
    if days < 365:
        return "%d개월" % (days // 30)
    years, rest = divmod(days, 365)
    months = rest // 30
    return "%d년 %d개월" % (years, months) if months else "%d년" % years


def nfc(s: str) -> str:
    """macOS 는 한글 파일명을 자모가 풀린 형태(NFD)로 줄 때가 많다."""
    return unicodedata.normalize("NFC", s)


def safe_text(s: str) -> str:
    return s.encode("utf-8", "replace").decode("utf-8")


def _char_width(ch: str) -> int:
    if unicodedata.combining(ch):
        return 0
    return 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1


def text_width(s: str) -> int:
    return sum(_char_width(ch) for ch in s)


def clip(s: str, width: int, tail: bool = False) -> str:
    """화면 폭에 맞게 자른다. tail=True 면 뒤쪽(파일 이름)을 남긴다."""
    if text_width(s) <= width:
        return s
    if width <= 1:
        return "…"
    kept: List[str] = []
    used = 0
    for ch in reversed(s) if tail else s:
        w = _char_width(ch)
        if used + w > width - 1:
            break
        kept.append(ch)
        used += w
    return "…" + "".join(reversed(kept)) if tail else "".join(kept) + "…"


def pad(s: str, width: int, right: bool = False) -> str:
    gap = " " * max(0, width - text_width(s))
    return gap + s if right else s + gap


def term_width() -> int:
    return max(70, min(shutil.get_terminal_size((100, 24)).columns, 130))


def _use_color() -> bool:
    return sys.stdout.isatty() and "NO_COLOR" not in os.environ and os.environ.get("TERM") != "dumb"


def _c(text: str, code: str) -> str:
    return "\033[%sm%s\033[0m" % (code, text) if _use_color() else text


def bold(s: str) -> str:
    return _c(s, "1")


def dim(s: str) -> str:
    return _c(s, "2")


def red(s: str) -> str:
    return _c(s, "31")


def green(s: str) -> str:
    return _c(s, "32")


def yellow(s: str) -> str:
    return _c(s, "33")


def cyan(s: str) -> str:
    return _c(s, "36")


def out(text: str = "") -> None:
    print(safe_text(text))


def heading(text: str) -> None:
    out()
    out(bold("■ " + text))


class Progress:
    """터미널에서만 보이는 한 줄짜리 진행 표시."""

    def __init__(self, label: str) -> None:
        self.label = label
        self.count = 0
        self._last = 0.0
        self._tty = sys.stderr.isatty()

    def tick(self, n: int = 1) -> None:
        self.count += n
        if self._tty and time.monotonic() - self._last > 0.15:
            self._last = time.monotonic()
            sys.stderr.write("\r%s… %s개" % (self.label, format(self.count, ",")))
            sys.stderr.flush()

    def done(self) -> None:
        if self._tty:
            sys.stderr.write("\r" + " " * 50 + "\r")
            sys.stderr.flush()


# ──────────────────────────────────────────────────────────────────────────
# macOS 전용 기능 (다른 OS 에서는 조용히 꺼진다)
# ──────────────────────────────────────────────────────────────────────────


def _load_getxattr():
    if not IS_MAC:
        return None
    for target in (None, ctypes.util.find_library("c")):
        try:
            fn = ctypes.CDLL(target, use_errno=True).getxattr
            fn.argtypes = [
                ctypes.c_char_p,
                ctypes.c_char_p,
                ctypes.c_void_p,
                ctypes.c_size_t,
                ctypes.c_uint32,
                ctypes.c_int,
            ]
            fn.restype = ctypes.c_ssize_t
            return fn
        except (OSError, AttributeError):
            continue
    return None


_GETXATTR = _load_getxattr()
_XATTR_NOFOLLOW = 0x0001
_LAST_USED_XATTR = b"com.apple.lastuseddate#PS"


def read_last_used_xattr(path: str) -> Optional[float]:
    """Finder 의 '최근 사용일'. 16바이트(초 + 나노초)로 저장되어 있다."""
    if _GETXATTR is None:
        return None
    buf = ctypes.create_string_buffer(32)
    try:
        n = _GETXATTR(os.fsencode(path), _LAST_USED_XATTR, buf, 32, 0, _XATTR_NOFOLLOW)
    except (OSError, ValueError, ctypes.ArgumentError):
        return None
    if n < 16:
        return None
    sec, nsec = struct.unpack("<qq", buf.raw[:16])
    if sec <= 0 or sec > time.time() + DAY:
        return None
    return sec + (nsec / 1e9 if 0 <= nsec < 10**9 else 0.0)


_DOWNLOAD_XATTRS = (b"com.apple.quarantine", b"com.apple.metadata:kMDItemWhereFroms")


def has_download_mark(path: str) -> bool:
    """인터넷에서 내려받은 파일에 macOS 가 붙여 두는 표시가 있는지."""
    if _GETXATTR is None:
        return False
    raw = os.fsencode(path)
    for name in _DOWNLOAD_XATTRS:
        try:
            if _GETXATTR(raw, name, None, 0, 0, _XATTR_NOFOLLOW) >= 0:
                return True
        except (OSError, ValueError, ctypes.ArgumentError):
            return False
    return False


def is_dataless(st: os.stat_result) -> bool:
    """내용을 내려받지 않은 파일인지. stat 만으로 알 수 있어 다운로드가 일어나지 않는다."""
    return bool(getattr(st, "st_flags", 0) & SF_DATALESS)


_STUB_MAX_BYTES = 64 * 1024


def is_stub_name(name: str) -> bool:
    return name.startswith(".") and name.endswith(".icloud") and len(name) > len("..icloud")


def parse_icloud_stub(path: str, st: Optional[os.stat_result] = None) -> Optional[Tuple[str, int]]:
    """구형 macOS 의 '.이름.icloud' 자리표시 파일 → (실제 이름, 실제 크기)."""
    try:
        if st is None:
            st = os.lstat(path)
        # 자리표시 파일은 이 Mac 에 있는 아주 작은 plist 다. 그렇지 않은 파일은 열지 않는다
        # (내려받지 않은 파일을 열면 다운로드가 시작된다).
        if not stat.S_ISREG(st.st_mode) or is_dataless(st) or st.st_size > _STUB_MAX_BYTES:
            return None
        with open(path, "rb") as fh:
            info = plistlib.load(fh)
        name = info.get("NSURLNameKey")
        size = info.get("NSURLFileSizeKey")
        # 이름은 같은 폴더 안의 파일 이름이어야 한다. 다른 곳을 가리키는 값은 믿지 않는다.
        if (
            isinstance(name, str)
            and isinstance(size, int)
            and size >= 0
            and name not in ("", ".", "..")
            and "/" not in name
            and "\x00" not in name
        ):
            return name, size
    except Exception:
        pass
    return None


def icloud_quota_remaining() -> Optional[int]:
    """`brctl quota` 가 알려 주는 iCloud 남은 용량(바이트). 모르면 None."""
    if not IS_MAC:
        return None
    try:
        proc = subprocess.run(["brctl", "quota"], capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.SubprocessError):
        return None
    m = re.search(r"(-?\d[\d,]*)\s+bytes", proc.stdout or "")
    return int(m.group(1).replace(",", "")) if m else None


_JXA_SHARED = """
ObjC.import("Foundation");
function js(x) { return (typeof x === "string") ? x : ObjC.unwrap(x); }
function run(argv) {
  var key = $[argv[0]];
  if (key === undefined || key === null) { key = argv[0]; }
  var dirKey = $.NSURLIsDirectoryKey;
  if (dirKey === undefined || dirKey === null) { dirKey = "NSURLIsDirectoryKey"; }
  var keyName = js(key), dirName = js(dirKey);
  var keys = $.NSMutableArray.alloc.init;
  keys.addObject(key);
  keys.addObject(dirKey);
  var fm = $.NSFileManager.defaultManager;
  var checked = 0, errors = 0, found = [];
  for (var r = 1; r < argv.length; r++) {
    var root = $.NSURL.fileURLWithPath(argv[r]);
    var prefix = js(root.path) + "/";
    var all = fm.enumeratorAtURLIncludingPropertiesForKeysOptionsErrorHandler(root, keys, 2, null).allObjects;
    var n = all.count;
    for (var i = 0; i < n; i++) {
      var u = all.objectAtIndex(i);
      checked++;
      try {
        var d = ObjC.deepUnwrap(u.resourceValuesForKeysError(keys, null));
        var p = js(u.path);
        if (!(dirName in d) || p.indexOf(prefix) !== 0) { errors++; }
        else if (d[keyName]) { found.push((r - 1) + "\\t" + p.substring(prefix.length)); }
      } catch (e) { errors++; }
    }
  }
  return "checked=" + checked + " errors=" + errors + "\\n" + found.join("\\n");
}
"""


def find_flagged_paths(root_paths: Sequence[str], key: str = "NSURLUbiquitousItemIsSharedKey") -> Optional[Set[str]]:
    """폴더 아래에서 주어진 속성(기본: iCloud '공유 중')이 켜진 경로들. 알 수 없으면 None.

    'errors' 가 하나라도 있으면 결과를 믿지 않는다. 조회가 통째로 실패했는데
    '공유 항목 없음'으로 잘못 읽는 일을 막기 위해서다.
    """
    if not IS_MAC or not root_paths:
        return set()
    try:
        proc = subprocess.run(
            ["osascript", "-l", "JavaScript", "-e", _JXA_SHARED, key] + list(root_paths),
            capture_output=True,
            text=True,
            timeout=1800,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    lines = (proc.stdout or "").split("\n")
    head = re.fullmatch(r"checked=(\d+) errors=(\d+)", lines[0].strip())
    # 하나도 살펴보지 못했다면(권한 문제 등) '없음'이 아니라 '모름'이다.
    if proc.returncode != 0 or not head or int(head.group(1)) == 0 or int(head.group(2)) > 0:
        return None
    found: Set[str] = set()
    for line in lines[1:]:
        # "폴더 번호<TAB>그 폴더 안에서의 경로" — 우리가 넘긴 폴더 경로에 그대로 이어 붙인다.
        index, tab, rel = line.partition("\t")
        if tab and index.isdigit() and int(index) < len(root_paths) and rel:
            found.add(nfc(os.path.join(root_paths[int(index)], rel)))
    return found


# 한 묶음을 Finder 에 한 번에 부탁한다 (확인 창이 뜨더라도 묶음마다 한 번).
# 한꺼번에 옮기지 못하면 하나씩 다시 시도한다. 이미 옮겨진 것은 경로가 없어져 건너뛰게 된다.
_AS_TRASH = """
on run argv
    set failed to ""
    set okPaths to {}
    set okItems to {}
    repeat with p in argv
        set thePath to (contents of p) as text
        try
            set theItem to (POSIX file thePath) as alias
            set end of okItems to theItem
            set end of okPaths to thePath
        on error errMsg number errNum
            set failed to failed & thePath & tab & (errNum as text) & tab & errMsg & linefeed
        end try
    end repeat
    if (count of okItems) is 0 then return "#none" & linefeed & failed
    try
        with timeout of 1500 seconds
            tell application "Finder" to delete okItems
        end timeout
        return "#list" & linefeed & failed
    end try
    repeat with q in okPaths
        set thePath to (contents of q) as text
        try
            set theItem to (POSIX file thePath) as alias
            with timeout of 600 seconds
                tell application "Finder" to delete theItem
            end timeout
        on error errMsg number errNum
            set failed to failed & thePath & tab & (errNum as text) & tab & errMsg & linefeed
        end try
    end repeat
    return "#single" & linefeed & failed
end run
"""

TRASH_MODES: List[str] = []  # 시험용: 마지막 요청들이 어떤 방식으로 처리됐는지 (#list / #single / #none)


def finder_trash(paths: Sequence[str]) -> Dict[str, str]:
    """Finder 에게 휴지통으로 옮겨 달라고 한다. 실패한 경로 → 이유."""
    if not IS_MAC:
        return {p: "휴지통 이동은 macOS 에서만 됩니다" for p in paths}
    try:
        proc = subprocess.run(
            ["osascript", "-e", _AS_TRASH] + list(paths),
            capture_output=True,
            text=True,
            timeout=1800,
        )
    except subprocess.TimeoutExpired:
        return {p: "Finder 응답 시간 초과" for p in paths if os.path.lexists(p)}
    except OSError as err:
        return {p: "osascript 실행 실패: %s" % err for p in paths}
    reasons: Dict[str, str] = {}
    for line in (proc.stdout or "").splitlines():
        if line.startswith("#") and "\t" not in line:
            TRASH_MODES.append(line)
            continue
        parts = line.split("\t")
        if len(parts) >= 3:
            reasons[parts[0]] = "%s (%s)" % (parts[2], parts[1])
    generic = (proc.stderr or "").strip() or "Finder 가 옮기지 못했습니다"
    # 결과는 메시지가 아니라 '실제로 사라졌는지'로 판단한다.
    return {p: reasons.get(p, generic) for p in paths if os.path.lexists(p)}


# ──────────────────────────────────────────────────────────────────────────
# 파일 분류 규칙
# ──────────────────────────────────────────────────────────────────────────

KIND_EXTS: List[Tuple[str, Set[str]]] = [
    ("사진", set("jpg jpeg png heic heif gif tif tiff bmp webp raw cr2 cr3 nef arw dng orf rw2 svg".split())),
    ("동영상", set("mov mp4 m4v avi mkv wmv flv webm mts m2ts 3gp mpg mpeg ts vob".split())),
    ("오디오", set("mp3 m4a wav aiff aif flac aac ogg wma caf opus".split())),
    (
        "문서",
        set(
            "pdf doc docx ppt pptx xls xlsx hwp hwpx pages numbers key txt md rtf rtfd csv tex "
            "epub odt ods odp".split()
        ),
    ),
    ("압축 파일", set("zip rar 7z tar gz tgz bz2 xz alz egg tar.gz tar.bz2 tar.xz".split())),
    ("설치 파일", set("dmg pkg mpkg iso exe msi apk ipa xip deb rpm appimage".split())),
    ("디자인·3D", set("psd psb ai sketch fig xd indd blend stl obj fbx dwg dxf".split())),
    (
        "코드·데이터",
        set(
            "py ipynb js ts jsx tsx c h cpp hpp m mm swift java kt go rs rb php sh json xml yml yaml "
            "sql db sqlite mat npy npz h5 hdf5 pkl parquet bib sty cls".split()
        ),
    ),
]
EXT_KIND = {ext: kind for kind, exts in KIND_EXTS for ext in exts}

INSTALLER_EXTS = set("dmg pkg mpkg iso exe msi apk ipa xip deb rpm appimage".split())
# 디스크 이미지는 직접 만든 보관함(암호화 이미지 등)일 수도 있다. 내려받은 것일 때만 설치 파일로 본다.
DISK_IMAGE_EXTS = {"dmg", "iso"}
IMAGE_VIDEO_EXTS = set("png jpg jpeg heic tiff gif pdf mov mp4".split())

JUNK_EXTS = set("crdownload part partial download opdownload temp swp swo".split())
JUNK_NAMES = {"thumbs.db", "ehthumbs.db", "desktop.ini"}
JUNK_PREFIXES = ("~$", ".~lock.", "._")
JUNK_DIRS = {
    "__macosx",
    ".spotlight-v100",
    ".fseventsd",
    ".temporaryitems",
    ".trashes",
    "$recycle.bin",
    "system volume information",
    ".documentrevisions-v100",
}

# 다시 설치하거나 빌드하면 복구되는 폴더
DEV_CACHE_ALWAYS = {
    "node_modules",
    "__pycache__",
    ".venv",
    ".tox",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    ".gradle",
    "deriveddata",
    ".next",
    ".nuxt",
    ".parcel-cache",
    ".dart_tool",
    "bower_components",
    ".ipynb_checkpoints",
    ".terraform",
}
DEV_CACHE_IF_SIBLING = {
    "pods": ("podfile",),
    "target": ("cargo.toml", "pom.xml"),
    ".build": ("package.swift",),
    "build": ("build.gradle", "build.gradle.kts"),
}
DEV_CACHE_IF_CHILD = {"venv": "pyvenv.cfg", "env": "pyvenv.cfg"}

# Finder 가 파일 하나처럼 보여 주는 폴더. 안쪽 파일을 따로 건드리면 망가진다.
BUNDLE_EXTS = set(
    "app bundle framework plugin kext prefpane qlgenerator saver component vst vst3 wdgt "
    "pages numbers key rtfd photoslibrary photolibrary aplibrary fcpbundle imovielibrary "
    "tvlibrary musiclibrary logicx band xcodeproj xcworkspace xcarchive playground "
    "playgroundbook sparsebundle pkg mpkg download scriv graffle oo3 ofocus textbundle "
    "pvm vmwarevm utm docset lrdata dtbase2".split()
)

# 이 표시가 있는 폴더는 '프로젝트'로 보고 통째로만 다룬다.
# (최근에 쓰는 논문·코드 폴더 안의 오래된 그림 파일 같은 것을 낱개로 지우지 않기 위해서)
PROJECT_MARKERS = {
    ".git",
    ".hg",
    ".svn",
    "package.json",
    "pyproject.toml",
    "setup.py",
    "requirements.txt",
    "cargo.toml",
    "go.mod",
    "pom.xml",
    "build.gradle",
    "build.gradle.kts",
    "cmakelists.txt",
    "makefile",
    "gemfile",
    "composer.json",
    "package.swift",
    "podfile",
    "pubspec.yaml",
    ".obsidian",
    ".latexmkrc",
    "latexmkrc",
}
PROJECT_MARKER_EXTS = {"xcodeproj", "xcworkspace", "sln", "rproj", "csproj", "uproject"}
LATEX_COMPANION_EXTS = {"bib", "cls", "sty", "bst", "bbl", "aux"}
LATEX_FIGURE_DIRS = {"figures", "figs", "fig", "images", "img"}
NO_PROJECT_TOPLEVEL = {"desktop", "documents", "downloads"}

SCREENSHOT_RE = re.compile(
    r"^(스크린샷|화면 기록|화면 캡처|screenshot|screen shot|screen recording|"
    r"simulator screen ?shot|simulator screen recording)",
    re.I,
)
COPY_RE = re.compile(r"( copy( \d+)?| 복사본( \d+)?| ?\(\d+\)| \d+)$", re.I)

UNIT_KIND = {
    "folder": "폴더",
    "project": "프로젝트 폴더",
    "devcache": "개발 캐시",
    "junkdir": "기타",
    "bundle": "패키지",
}


_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")


def ext_of(name: str) -> str:
    low = name.lower()
    for multi in (".tar.gz", ".tar.bz2", ".tar.xz"):
        if low.endswith(multi):
            return multi[1:]
    base, dot, ext = low.rpartition(".")
    return ext if dot and base else ""


def is_unsynced_name(name: str) -> bool:
    """iCloud 가 아예 올리지 않는 이름. 용량을 차지하지 않으므로 계산에서 뺀다."""
    low = name.lower()
    return low == ".ds_store" or low == "tmp" or low.endswith(".tmp") or ".nosync" in low


def is_local_only_name(name: str) -> bool:
    """iCloud 에 올라가지 않아 이 Mac 에만 있는 것 (.nosync, tmp, *.tmp). 지우면 어디에도 남지 않는다."""
    return is_unsynced_name(name) and name.lower() != ".ds_store"


def is_junk_file(low_name: str) -> bool:
    return (
        low_name in JUNK_NAMES
        or low_name.startswith(JUNK_PREFIXES)
        or ext_of(low_name) in JUNK_EXTS
    )


def is_devcache_dir(low_name: str, path: str, siblings: Set[str]) -> bool:
    if low_name in DEV_CACHE_ALWAYS:
        return True
    need = DEV_CACHE_IF_SIBLING.get(low_name)
    if need and any(n in siblings for n in need):
        return True
    child = DEV_CACHE_IF_CHILD.get(low_name)
    return bool(child and os.path.lexists(os.path.join(path, child)))


def dir_unit_kind(name: str, path: str, siblings: Set[str]) -> str:
    low = name.lower()
    if low in JUNK_DIRS:
        return "junkdir"
    if is_devcache_dir(low, path, siblings):
        return "devcache"
    if ext_of(name) in BUNDLE_EXTS:
        return "bundle"
    return ""


def is_project_dir(lower_names: Set[str]) -> bool:
    if lower_names & PROJECT_MARKERS:
        return True
    exts = {ext_of(n) for n in lower_names}
    if exts & PROJECT_MARKER_EXTS:
        return True
    return "tex" in exts and bool(exts & LATEX_COMPANION_EXTS or lower_names & LATEX_FIGURE_DIRS)


def is_excluded(rel: str, name: str, patterns: Sequence[str]) -> bool:
    for pat in patterns:
        p = nfc(pat).strip("/")
        if not p:
            continue
        if fnmatch.fnmatch(name, p) or fnmatch.fnmatch(rel, p) or rel == p or rel.startswith(p + "/"):
            return True
    return False


# ──────────────────────────────────────────────────────────────────────────
# 스캔
# ──────────────────────────────────────────────────────────────────────────


@dataclass
class Options:
    days: int = 365
    min_size: int = 10**6
    free: Optional[int] = None
    include_app_data: bool = False
    no_hash: bool = False
    no_group: bool = False
    use_atime: bool = False
    exclude: List[str] = field(default_factory=list)
    root: Optional[str] = None
    top: int = 15


@dataclass
class Root:
    label: str
    path: str
    kind: str  # "drive" | "app" | "trash"
    prefix: str = ""  # 이 폴더가 iCloud Drive 안에서 보이는 자리 (예: ~/Desktop → "Desktop")
    real: str = ""  # 심볼릭 링크를 푼 실제 경로 (필요할 때 채운다)


def real_root(root: Root) -> str:
    if not root.real:
        root.real = os.path.realpath(root.path)
    return root.real


@dataclass
class Item:
    path: str  # 실제 경로 (디스크에 적힌 그대로)
    container: str  # 표시용 묶음 이름 (iCloud Drive, 앱 이름, 휴지통)
    rel: str  # 묶음 안에서의 상대 경로 (NFC, 표시용)
    size: int  # iCloud 가 세는 크기 = 논리 크기
    mtime: float
    last_used: float
    local: bool = True  # 내용이 이 Mac 에 내려받아져 있는지
    is_dir: bool = False
    nfiles: int = 1
    unit: str = ""  # 통째로 다루는 폴더 종류: bundle / project / devcache / junkdir
    origin: str = "drive"  # drive / app / trash
    legacy_stub: bool = False
    excluded: bool = False
    blocked: bool = False  # 안을 다 확인하지 못했거나 .nosync 내용이 들어 있어 통째로 지우면 안 됨
    owner_rel: str = ""  # 프로젝트에서 따로 떼어 낸 캐시 폴더라면 그 프로젝트의 rel / path
    owner_path: str = ""
    # 중복 파일이라면 남겨 둘 원본. 지우기 직전에 원본이 그대로인지 다시 확인한다.
    keeper_path: str = ""
    keeper_size: int = -1
    keeper_mtime: float = -1.0
    problem: str = ""  # plan 파일에서 읽은 줄에 문제가 있으면 그 이유 (이 항목은 처리하지 않는다)
    # 분류 결과
    category: str = ""
    reason: str = ""
    selected: bool = False
    shared: Optional[bool] = False  # None = 확인 못 함
    keeper: bool = False

    @property
    def name(self) -> str:
        return self.rel.rsplit("/", 1)[-1]

    @property
    def ext(self) -> str:
        return ext_of(self.name)

    @property
    def display(self) -> str:
        # 이름에 줄바꿈 같은 제어 문자가 있으면 표가 깨지므로 화면에는 ? 로 보여 준다.
        return _CONTROL_RE.sub("?", "%s/%s" % (self.container, self.rel))

    @property
    def kind(self) -> str:
        if self.unit in ("folder", "project", "devcache", "junkdir"):
            return UNIT_KIND[self.unit]
        return EXT_KIND.get(self.ext, UNIT_KIND["bundle"] if self.unit == "bundle" else "기타")


@dataclass
class Agg:
    size: int = 0
    nfiles: int = 0
    mtime: float = 0.0
    last_used: float = 0.0
    local_size: int = 0
    blocked: bool = False  # 읽지 못한 곳이 있거나, iCloud 에 올라가지 않는 내용(.nosync·tmp)이 들어 있음
    excluded: bool = False  # --exclude 에 걸리는 것이 안에 들어 있음


@dataclass
class ScanResult:
    base: str
    roots: List[Root]
    started: float
    items: List[Item] = field(default_factory=list)
    usage: Dict[Tuple[str, str], List[int]] = field(default_factory=dict)  # [크기, 개수, 로컬 크기]
    errors: List[str] = field(default_factory=list)
    unsynced: int = 0
    maybe_dups: List[List[Item]] = field(default_factory=list)
    dirstats: Dict[Tuple[str, str], "DirStat"] = field(default_factory=dict)
    blocked_dirs: Set[Tuple[str, str]] = field(default_factory=set)  # (묶음 이름, 폴더 rel)

    def add_usage(self, root: Root, size: int, nfiles: int, local_size: int) -> None:
        slot = self.usage.setdefault((root.kind, root.label), [0, 0, 0])
        slot[0] += size
        slot[1] += nfiles
        slot[2] += local_size


def app_label(dirname: str) -> str:
    """'iCloud~md~obsidian' → 'obsidian', 'com~apple~Pages' → 'Pages'"""
    return nfc(dirname.rsplit("~", 1)[-1]) or dirname


def discover_roots(custom_root: Optional[str]) -> Tuple[str, List[Root]]:
    if custom_root:
        base = os.path.abspath(os.path.expanduser(custom_root))
        if not os.path.isdir(base):
            raise CleanerError("폴더가 없습니다: %s" % base)
        roots = [Root(nfc(os.path.basename(base)) or base, base, "drive")]
        trash = os.path.join(base, ".Trash")
        if os.path.isdir(trash) and not os.path.islink(trash):
            roots.append(Root("휴지통", trash, "trash"))
        return base, roots

    base = MOBILE_DOCS
    if not os.path.isdir(base):
        raise CleanerError(
            "iCloud Drive 폴더를 찾지 못했습니다: %s\n"
            "  · 이 도구는 iCloud Drive 가 켜져 있는 Mac 에서 실행해야 합니다.\n"
            "  · 시스템 설정 → (내 이름) → iCloud → iCloud Drive 가 켜져 있는지 확인하세요.\n"
            "  · 다른 폴더로 시험해 보려면 --root <폴더> 를 쓰세요." % base
        )
    drive = os.path.join(base, CLOUD_DOCS)
    try:
        names = sorted(os.listdir(base))
        if os.path.isdir(drive):
            os.listdir(drive)
    except PermissionError:
        raise CleanerError(
            "iCloud Drive 폴더를 읽을 권한이 없습니다.\n"
            "  시스템 설정 → 개인정보 보호 및 보안 → 파일 및 폴더(또는 전체 디스크 접근 권한)에서\n"
            "  터미널 앱의 iCloud Drive 접근을 허용한 뒤 다시 실행하세요."
        )
    roots: List[Root] = []
    if os.path.isdir(drive):
        roots.append(Root("iCloud Drive", drive, "drive"))
        # '데스크탑 및 문서 폴더' 동기화를 켜면 iCloud Drive 안의 Desktop·Documents 가
        # 홈 폴더를 가리키는 링크일 수 있다. 그때는 홈 폴더 쪽을 iCloud Drive 의 일부로 본다.
        for name in ("Desktop", "Documents"):
            link, home_dir = os.path.join(drive, name), os.path.join(HOME, name)
            if (os.path.islink(link) and os.path.isdir(home_dir) and not os.path.islink(home_dir)
                    and os.path.realpath(link) == os.path.realpath(home_dir)):
                roots.append(Root("iCloud Drive", home_dir, "drive", prefix=name))
    for trash in (os.path.join(base, ".Trash"), os.path.join(drive, ".Trash")):
        if os.path.isdir(trash) and not os.path.islink(trash):
            roots.append(Root("휴지통", trash, "trash"))
    seen: Dict[str, int] = defaultdict(int)
    for name in names:
        seen[app_label(name)] += 1
    for name in names:
        full = os.path.join(base, name)
        if name == CLOUD_DOCS or name.startswith(".") or os.path.islink(full) or not os.path.isdir(full):
            continue
        label = app_label(name) if seen[app_label(name)] == 1 else nfc(name)
        roots.append(Root("앱: " + label, full, "app"))
    return base, roots


@dataclass
class _Facts:
    size: int
    mtime: float
    last_used: float
    local: bool
    stub_name: str = ""


def file_facts(path: str, name: str, st: os.stat_result, opts: Options) -> _Facts:
    size = st.st_size
    local = not is_dataless(st)
    stub_name = ""
    if is_stub_name(name):
        info = parse_icloud_stub(path, st)
        if info:
            stub_name, size = info
            local = False
    # 수정일·생성일·Finder 의 '최근 사용일' 중 가장 최근. 접근 시각(atime)은 macOS 에서
    # 읽을 때마다 갱신되지 않고 동기화 때 바뀌기도 해서 기본으로는 쓰지 않는다.
    used = max(st.st_mtime, getattr(st, "st_birthtime", 0.0) or 0.0)
    if opts.use_atime:
        used = max(used, st.st_atime)
    opened = read_last_used_xattr(path)
    if opened:
        used = max(used, opened)
    return _Facts(size, st.st_mtime, used, local, stub_name)


def _listdir(path: str, errors: List[str]) -> Optional[List[os.DirEntry]]:
    try:
        with os.scandir(path) as it:
            return list(it)
    except OSError as err:
        errors.append("%s: %s" % (path, err.strerror or err))
        return None


def aggregate(
    path: str,
    opts: Options,
    errors: List[str],
    extract_devcache: bool = False,
    prog: Optional[Progress] = None,
    rel: Optional[str] = None,
) -> Tuple[Agg, List[str]]:
    """폴더 하나를 통째로 합산한다. extract_devcache 면 개발 캐시 폴더는 따로 돌려준다.

    rel(묶음 안에서의 상대 경로)을 주면 --exclude 에 걸리는 것이 안에 있는지도 본다.
    """
    agg = Agg()
    extracted: List[str] = []
    patterns = opts.exclude if rel is not None else []
    try:
        own_mtime = os.lstat(path).st_mtime
    except OSError:
        own_mtime = 0.0
    stack = [(path, rel or "")]
    while stack:
        dpath, drel = stack.pop()
        entries = _listdir(dpath, errors)
        if entries is None:
            agg.blocked = True
            continue
        siblings = {nfc(e.name).lower() for e in entries}
        for e in entries:
            name = nfc(e.name)
            if is_unsynced_name(name):
                agg.blocked = agg.blocked or is_local_only_name(name)
                continue
            erel = drel + "/" + name
            try:
                if e.is_symlink():
                    continue
                if e.is_dir(follow_symlinks=False):
                    if extract_devcache and is_devcache_dir(name.lower(), e.path, siblings):
                        extracted.append(e.path)
                        continue
                    if patterns and is_excluded(erel, name, patterns):
                        agg.excluded = True
                    stack.append((e.path, erel))
                    continue
                st = e.stat(follow_symlinks=False)
            except OSError:
                agg.blocked = True
                continue
            if not stat.S_ISREG(st.st_mode):
                continue
            if patterns and is_excluded(erel, name, patterns):
                agg.excluded = True
            f = file_facts(e.path, name, st, opts)
            agg.size += f.size
            agg.nfiles += 1
            agg.mtime = max(agg.mtime, f.mtime)
            agg.last_used = max(agg.last_used, f.last_used)
            if f.local:
                agg.local_size += f.size
            if prog:
                prog.tick()
    if not agg.nfiles:
        agg.mtime = own_mtime
    # 폴더에 무언가 넣거나 뺀 것도 '사용'으로 친다. (mtime 은 파일만 본다: 바뀜 감지용)
    agg.last_used = max(agg.last_used, own_mtime)
    return agg, extracted


def _rel_to(root: Root, path: str) -> str:
    rel = nfc(os.path.relpath(path, root.path)).replace(os.sep, "/")
    return root.prefix + "/" + rel if root.prefix else rel


def _add_unit(
    root: Root,
    path: str,
    rel: str,
    unit: str,
    excluded: bool,
    opts: Options,
    result: ScanResult,
    prog: Progress,
    owner: Tuple[str, str] = ("", ""),
) -> None:
    agg, extracted = aggregate(path, opts, result.errors, extract_devcache=(unit == "project"),
                               prog=prog, rel=rel)
    result.items.append(
        Item(
            path=path,
            container=root.label,
            rel=rel,
            size=agg.size,
            mtime=agg.mtime,
            last_used=agg.last_used,
            local=agg.local_size == agg.size,
            is_dir=True,
            nfiles=agg.nfiles,
            unit=unit,
            origin=root.kind,
            excluded=excluded or agg.excluded,
            blocked=agg.blocked,
            owner_rel=owner[0],
            owner_path=owner[1],
        )
    )
    result.add_usage(root, agg.size, agg.nfiles, agg.local_size)
    for sub in extracted:
        sub_rel = _rel_to(root, sub)
        sub_excl = excluded or is_excluded(sub_rel, sub_rel.rsplit("/", 1)[-1], opts.exclude)
        _add_unit(root, sub, sub_rel, "devcache", sub_excl, opts, result, prog, owner=(rel, path))


def _scan_itemized(root: Root, opts: Options, result: ScanResult, prog: Progress) -> None:
    start_excl = bool(root.prefix) and is_excluded(root.prefix, root.prefix, opts.exclude)
    stack: List[Tuple[str, str, bool]] = [(root.path, root.prefix, start_excl)]
    while stack:
        dpath, drel, dexcl = stack.pop()
        entries = _listdir(dpath, result.errors)
        if entries is None:
            result.blocked_dirs.add((root.label, drel))
            continue
        siblings = {nfc(e.name).lower() for e in entries}
        if drel and not ("/" not in drel and drel.lower() in NO_PROJECT_TOPLEVEL):
            if is_project_dir(siblings):
                _add_unit(root, dpath, drel, "project", dexcl, opts, result, prog)
                continue
        for e in entries:
            name = nfc(e.name)
            if is_unsynced_name(name):
                result.unsynced += 1
                if is_local_only_name(name):
                    result.blocked_dirs.add((root.label, drel))
                continue
            try:
                if e.is_symlink():
                    continue
                isdir = e.is_dir(follow_symlinks=False)
            except OSError:
                result.blocked_dirs.add((root.label, drel))
                continue
            rel = name if not drel else drel + "/" + name
            excl = dexcl or is_excluded(rel, name, opts.exclude)
            if not drel and name.startswith(".") and not name.endswith(".icloud"):
                excl = True  # 맨 위의 숨김 항목은 시스템이 쓰는 것일 수 있어 후보로 내지 않는다
            if isdir:
                if not drel and name == ".Trash":
                    continue  # 휴지통은 따로 센다
                unit = dir_unit_kind(name, e.path, siblings)
                if unit:
                    _add_unit(root, e.path, rel, unit, excl, opts, result, prog)
                else:
                    stack.append((e.path, rel, excl))
                continue
            try:
                st = e.stat(follow_symlinks=False)
            except OSError as err:
                result.errors.append("%s: %s" % (e.path, err.strerror or err))
                result.blocked_dirs.add((root.label, drel))
                continue
            if not stat.S_ISREG(st.st_mode):
                continue
            f = file_facts(e.path, name, st, opts)
            if f.stub_name:
                stub = nfc(f.stub_name)
                rel = stub if not drel else drel + "/" + stub
            result.items.append(
                Item(
                    path=e.path,
                    container=root.label,
                    rel=rel,
                    size=f.size,
                    mtime=f.mtime,
                    last_used=f.last_used,
                    local=f.local,
                    origin=root.kind,
                    legacy_stub=bool(f.stub_name),
                    excluded=excl,
                )
            )
            result.add_usage(root, f.size, 1, f.size if f.local else 0)
            prog.tick()


def _scan_trash(root: Root, opts: Options, result: ScanResult, prog: Progress) -> None:
    entries = _listdir(root.path, result.errors)
    if entries is None:
        return
    for e in entries:
        name = nfc(e.name)
        if name == ".DS_Store":
            continue
        try:
            if e.is_symlink():
                continue
            if e.is_dir(follow_symlinks=False):
                agg, _ = aggregate(e.path, opts, result.errors, prog=prog)
                item = Item(e.path, root.label, name, agg.size, agg.mtime, agg.last_used,
                            local=agg.local_size == agg.size, is_dir=True, nfiles=agg.nfiles,
                            origin="trash")
                local_size = agg.local_size
            else:
                st = e.stat(follow_symlinks=False)
                f = file_facts(e.path, name, st, opts)
                item = Item(e.path, root.label, nfc(f.stub_name) or name, f.size, f.mtime,
                            f.last_used, local=f.local, origin="trash",
                            legacy_stub=bool(f.stub_name))
                local_size = f.size if f.local else 0
        except OSError:
            continue
        result.items.append(item)
        result.add_usage(root, item.size, item.nfiles, local_size)
        prog.tick()


def run_scan(base: str, roots: List[Root], opts: Options) -> ScanResult:
    result = ScanResult(base=base, roots=roots, started=time.time())
    prog = Progress("iCloud Drive 살펴보는 중")
    try:
        for root in roots:
            if root.kind == "trash":
                _scan_trash(root, opts, result, prog)
            elif root.kind == "drive" or opts.include_app_data:
                _scan_itemized(root, opts, result, prog)
            else:
                agg, _ = aggregate(root.path, opts, result.errors, prog=prog)
                result.add_usage(root, agg.size, agg.nfiles, agg.local_size)
    finally:
        prog.done()
    return result


# ──────────────────────────────────────────────────────────────────────────
# 정리 후보 고르기
# ──────────────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Category:
    key: str
    title: str
    tier: int
    hint: str


CATEGORIES = [
    Category("trash", "휴지통에 이미 있는 항목", 1, "휴지통을 비우기 전까지는 iCloud 용량을 계속 차지합니다"),
    Category("junk", "임시 파일·받다 만 파일", 1, "프로그램이 남긴 찌꺼기라 지워도 문제가 없습니다"),
    Category("devcache", "개발 캐시·의존성 폴더", 2, "node_modules 등. 다시 설치하거나 빌드하면 생깁니다"),
    Category("installer", "설치 파일", 2, ".dmg, .pkg 등. 필요하면 다시 받을 수 있습니다"),
    Category("duplicate", "내용이 똑같은 중복 파일", 2, "똑같은 파일 중 하나는 그대로 남깁니다"),
    Category("screenshot", "오래된 스크린샷·화면 기록", 3, "필요한 것이 섞여 있을 수 있으니 훑어보세요"),
    Category("old", "오랫동안 사용하지 않은 항목", 3, "하나씩 확인하고 고르세요"),
]
CATEGORY_BY_KEY = {c.key: c for c in CATEGORIES}
CATEGORY_ORDER = {c.key: i for i, c in enumerate(CATEGORIES)}
TIER_LABEL = {1: "안전", 2: "대체로 안전", 3: "검토 필요"}


def _quick_hash(path: str, size: int) -> bytes:
    h = hashlib.blake2b(digest_size=16)
    with open(path, "rb") as fh:
        h.update(fh.read(65536))
        if size > 131072:
            fh.seek(-65536, os.SEEK_END)
            h.update(fh.read(65536))
    return h.digest()


def _full_hash(path: str) -> bytes:
    h = hashlib.blake2b(digest_size=32)
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.digest()


def _still_local(item: Item) -> bool:
    """해시를 읽기 직전에 다시 확인한다. 내려받지 않은 파일을 읽으면 다운로드가 시작되기 때문."""
    try:
        st = os.lstat(item.path)
    except OSError:
        return False
    return stat.S_ISREG(st.st_mode) and not is_dataless(st) and st.st_size == item.size


def _keeper_rank(item: Item) -> Tuple:
    stem = item.name.rsplit(".", 1)[0]
    return (bool(COPY_RE.search(stem)), item.rel.count("/"), len(item.rel), item.mtime, item.rel)


def find_duplicates(files: List[Item], result: ScanResult) -> List[List[Item]]:
    """내용이 완전히 같은 파일 묶음. 각 묶음의 첫 항목이 남길 원본이다."""
    by_size: Dict[int, List[Item]] = defaultdict(list)
    for it in files:
        by_size[it.size].append(it)
    groups: List[List[Item]] = []
    prog = Progress("중복 파일 비교 중")
    try:
        for size, same in by_size.items():
            if len(same) < 2:
                continue
            local = [i for i in same if i.local and not i.legacy_stub]
            if len(local) < len(same):
                # 내려받지 않은 파일은 내용을 볼 수 없다 → 참고 정보로만 남긴다.
                by_ext: Dict[str, List[Item]] = defaultdict(list)
                for i in same:
                    by_ext[i.ext].append(i)
                for members in by_ext.values():
                    if len(members) > 1 and any(not m.local for m in members):
                        result.maybe_dups.append(sorted(members, key=_keeper_rank))
            if len(local) < 2:
                continue
            by_quick: Dict[bytes, List[Item]] = defaultdict(list)
            for i in local:
                try:
                    if _still_local(i):
                        by_quick[_quick_hash(i.path, size)].append(i)
                except OSError:
                    pass
                prog.tick()
            for cand in by_quick.values():
                if len(cand) < 2:
                    continue
                by_full: Dict[bytes, List[Item]] = defaultdict(list)
                for i in cand:
                    try:
                        if _still_local(i):
                            by_full[_full_hash(i.path)].append(i)
                    except OSError:
                        pass
                groups.extend(sorted(g, key=_keeper_rank) for g in by_full.values() if len(g) > 1)
    finally:
        prog.done()
    return groups


@dataclass
class DirStat:
    path: str
    origin: str
    size: int = 0
    nfiles: int = 0
    items: int = 0
    mtime: float = 0.0
    last_used: float = 0.0
    local: bool = True
    blocked: bool = False  # 사용자가 제외했거나, 중복 파일의 '남길 원본'이 들어 있음


def folder_stats(result: ScanResult) -> Dict[Tuple[str, str], DirStat]:
    """모든 폴더의 합계. 키는 (묶음 이름, 상대 경로)."""
    stats: Dict[Tuple[str, str], DirStat] = {}
    for it in result.items:
        if it.origin == "trash":
            continue
        # 프로젝트에서 떼어 낸 캐시 폴더는 그 프로젝트 자리에 있는 것으로 센다.
        parts = (it.owner_rel or it.rel).split("/")
        dpath = it.owner_path or it.path
        for depth in range(len(parts) - 1, 0, -1):
            dpath = os.path.dirname(dpath)
            st = stats.setdefault((it.container, "/".join(parts[:depth])), DirStat(dpath, it.origin))
            st.size += it.size
            st.nfiles += it.nfiles
            st.items += 1
            if it.nfiles:
                st.mtime = max(st.mtime, it.mtime)
            st.last_used = max(st.last_used, it.last_used)
            st.local = st.local and it.local
            st.blocked = st.blocked or it.excluded or it.keeper or it.blocked
    # 다 읽지 못한 폴더, .nosync 가 든 폴더: 그 폴더와 모든 상위 폴더를 통째 후보에서 뺀다.
    for container, rel in result.blocked_dirs:
        while rel:
            if (container, rel) in stats:
                stats[(container, rel)].blocked = True
            rel = rel.rpartition("/")[0]
    return stats


def _folder_item(container: str, rel: str, st: DirStat, now: float) -> Item:
    return Item(
        path=st.path, container=container, rel=rel, size=st.size, mtime=st.mtime,
        last_used=st.last_used, local=st.local, is_dir=True, nfiles=st.nfiles, unit="folder",
        origin=st.origin, category="old",
        reason="폴더 안의 모든 파일을 %s 동안 사용 안 함" % fmt_age(st.last_used, now),
    )


def group_cold_folders(result: ScanResult, cands: List[Item], opts: Options, now: float) -> List[Item]:
    """안의 모든 것이 오래된 폴더는 파일 하나하나 대신 폴더 하나로 묶는다.

    작은 파일이 수천 개 든 옛날 폴더도 놓치지 않고, 검토할 줄 수도 줄어든다.
    """
    stats = result.dirstats
    limit = opts.days * DAY

    def cold(key: Tuple[str, str]) -> bool:
        st = stats.get(key)
        if st is None or st.blocked or st.items < 2 or st.size < opts.min_size:
            return False
        if "/" not in key[1] and key[1].lower() in NO_PROJECT_TOPLEVEL:
            return False  # 데스크탑·문서 폴더 자체는 묶지 않는다
        return now - st.last_used >= limit

    chosen = {}
    for key in stats:
        parent = key[1].rpartition("/")[0]
        if cold(key) and not (parent and cold((key[0], parent))):
            chosen[key] = stats[key]

    def absorbed(item: Item) -> bool:
        rel = item.rel
        while "/" in rel:
            rel = rel.rpartition("/")[0]
            if (item.container, rel) in chosen:
                return True
        return False

    kept = [c for c in cands if c.origin == "trash" or not absorbed(c)]
    kept.extend(_folder_item(container, rel, st, now) for (container, rel), st in chosen.items())
    return kept


def expand_folder(folder: Item, result: ScanResult, opts: Options, now: float) -> List[Item]:
    """폴더 후보를 한 단계 펼친다: 바로 아래에 있는 폴더와 파일들."""
    children: List[Item] = []
    for (container, rel), st in result.dirstats.items():
        if (container == folder.container and rel.rpartition("/")[0] == folder.rel
                and st.size >= opts.min_size and not st.blocked):
            children.append(_folder_item(container, rel, st, now))
    for it in result.items:
        if it.origin == "trash" or it.container != folder.container or it.owner_rel or it.excluded or it.blocked:
            continue
        if it.rel.rpartition("/")[0] == folder.rel and it.size >= opts.min_size:
            it.category, it.reason = "old", "%s 동안 사용 안 함" % fmt_age(it.last_used, now)
            children.append(it)
    for child in children:
        child.shared = folder.shared
    children.sort(key=lambda i: _rank_key(i, now))
    return children


def _is_installer(item: Item) -> bool:
    if item.ext not in DISK_IMAGE_EXTS:
        return True
    # 디스크 이미지: Downloads 안에 있거나 '내려받은 파일' 표시가 있을 때만 설치 파일로 본다.
    # 아니면 '오래된 항목' 규칙만 적용된다 (자동으로 고르지 않는 등급).
    if "downloads" in [p.lower() for p in item.rel.split("/")[:-1]]:
        return True
    return has_download_mark(item.path)


def classify(result: ScanResult, opts: Options, now: float) -> List[Item]:
    """스캔한 항목에 분류를 붙이고, 정리 후보만 돌려준다."""
    cands: List[Item] = []
    pool: List[Item] = []

    def mark(item: Item, key: str, reason: str) -> None:
        item.category, item.reason = key, reason
        cands.append(item)

    for it in result.items:
        it.category, it.reason, it.keeper, it.selected = "", "", False, False
        it.keeper_path, it.keeper_size, it.keeper_mtime = "", -1, -1.0
        if it.origin == "trash":
            mark(it, "trash", "이미 휴지통에 있음")
            continue
        if it.excluded or (it.blocked and it.unit not in ("devcache", "junkdir")):
            continue
        age = now - it.last_used
        if it.unit == "junkdir" or (it.unit in ("", "bundle") and is_junk_file(it.name.lower())):
            if age >= JUNK_MIN_AGE:
                mark(it, "junk", "임시 폴더" if it.is_dir else "임시 파일 또는 받다 만 파일")
            continue
        if it.unit == "devcache":
            if it.size >= DEVCACHE_MIN_SIZE:
                mark(it, "devcache", "다시 설치·빌드하면 생기는 폴더")
            continue
        if it.ext in INSTALLER_EXTS and it.unit in ("", "bundle") and _is_installer(it):
            if age >= INSTALLER_MIN_AGE and it.size >= opts.min_size:
                mark(it, "installer", "설치 파일 · %s 동안 사용 안 함" % fmt_age(it.last_used, now))
                continue
        pool.append(it)

    if not opts.no_hash:
        plain = [i for i in pool if not i.is_dir and i.size >= opts.min_size]
        for group in find_duplicates(plain, result):
            keeper = group[0]
            keeper.keeper = True  # 원본은 이번 실행에서 다른 후보로도 올리지 않는다
            for dup in group[1:]:
                mark(dup, "duplicate", "'%s' 와 내용이 같음" % keeper.display)
                dup.keeper_path, dup.keeper_size, dup.keeper_mtime = keeper.path, keeper.size, keeper.mtime

    shot_age = min(opts.days, SCREENSHOT_MAX_DAYS) * DAY
    old_age = opts.days * DAY
    for it in pool:
        if it.category or it.keeper:
            continue
        age = now - it.last_used
        if (
            not it.is_dir
            and it.ext in IMAGE_VIDEO_EXTS
            and SCREENSHOT_RE.match(it.name)
            and age >= shot_age
        ):
            mark(it, "screenshot", "스크린샷/화면 기록 · %s 전" % fmt_age(it.last_used, now))
        elif age >= old_age and it.size >= opts.min_size:
            if it.unit == "project":
                mark(it, "old", "프로젝트 폴더 · 안의 모든 파일을 %s 동안 사용 안 함" % fmt_age(it.last_used, now))
            else:
                mark(it, "old", "%s 동안 사용 안 함" % fmt_age(it.last_used, now))

    result.dirstats = folder_stats(result)
    if not opts.no_group:
        cands = group_cold_folders(result, cands, opts, now)
    cands.sort(key=lambda i: _rank_key(i, now))
    return cands


def _rank_key(item: Item, now: float) -> Tuple:
    if item.category == "old":
        score = item.size * max(1.0, (now - item.last_used) / DAY)
    else:
        score = float(item.size)
    return (CATEGORY_ORDER.get(item.category, 99), -score, item.rel)


def mark_shared(cands: List[Item], roots: List[Root], opts: Options) -> None:
    """다른 사람과 공유 중인 항목을 표시한다 (지우면 상대방에게서도 사라질 수 있다)."""
    live = [i for i in cands if i.origin != "trash"]
    if not IS_MAC or not live:
        return
    tty = sys.stderr.isatty()
    if tty:
        sys.stderr.write("\r공유 중인 항목 확인 중…")
        sys.stderr.flush()
    scanned = [r.path for r in roots if r.kind == "drive" or (r.kind == "app" and opts.include_app_data)]
    shared = find_flagged_paths(scanned)
    if tty:
        sys.stderr.write("\r" + " " * 40 + "\r")
    for it in live:
        if shared is None:
            it.shared = None
            continue
        path = nfc(it.path)
        hit, probe = False, path
        while len(probe) > 1 and not hit:  # 자신 또는 상위 폴더가 공유 중
            hit = probe in shared
            probe = os.path.dirname(probe)
        if not hit and it.is_dir:  # 폴더 안에 공유 항목이 들어 있음
            hit = any(sp.startswith(path + "/") for sp in shared)
        it.shared = hit
        if hit:
            it.reason = "[공유 중] " + it.reason


def preselect(cands: List[Item], target: Optional[int]) -> None:
    """목표가 없으면 '안전'·'대체로 안전' 등급만, 있으면 목표를 채울 만큼만 미리 고른다."""
    for it in cands:
        it.selected = False
    total = 0
    for it in cands:  # 이미 안전한 분류부터 정렬되어 있다
        if it.shared is True:
            continue
        if target is None:
            it.selected = CATEGORY_BY_KEY[it.category].tier <= 2
        elif total < target:
            it.selected = True
            total += it.size


def prepare(opts: Options) -> Tuple[ScanResult, List[Item], float]:
    base, roots = discover_roots(opts.root)
    result = run_scan(base, roots, opts)
    now = time.time()
    cands = classify(result, opts, now)
    mark_shared(cands, roots, opts)
    return result, cands, now


# ──────────────────────────────────────────────────────────────────────────
# 리포트
# ──────────────────────────────────────────────────────────────────────────


def _bar(value: int, top: int, width: int = 24) -> str:
    if top <= 0 or value <= 0:
        return ""
    return "█" * max(1, int(round(width * value / top)))


def _table(rows: List[Tuple[str, int, str]], name_width: int = 30, limit: int = 0) -> None:
    """(이름, 크기, 덧붙일 말) 을 크기순 막대 표로 찍는다."""
    rows = sorted(rows, key=lambda r: -r[1])
    rest = rows[limit:] if limit else []
    rows = rows[:limit] if limit else rows
    top = rows[0][1] if rows else 0
    for name, size, note in rows:
        out("  %s %s  %s %s" % (
            pad(clip(name, name_width), name_width),
            pad(fmt_size(size), 9, right=True),
            cyan(pad(_bar(size, top), 24)),
            dim(note),
        ))
    if rest:
        out(dim("  %s %s" % (
            pad("… 그 밖 %d개" % len(rest), name_width),
            pad(fmt_size(sum(r[1] for r in rest)), 9, right=True),
        )))


def item_line(index: Optional[int], item: Item, width: int) -> str:
    left = "%s%s  %s  %s  " % (
        ("%4d. " % index) if index is not None else "  ",
        pad(fmt_size(item.size), 9, right=True),
        fmt_date(item.last_used),
        pad("Mac" if item.local else "클라우드", 8),
    )
    note = "  [폴더 · 파일 %s개]" % format(item.nfiles, ",") if item.is_dir else ""
    room = max(20, width - text_width(left) - text_width(note))
    return left + clip(item.display + ("/" if item.is_dir else ""), room, tail=True) + dim(note)


def summarize(cands: Iterable[Item]) -> Dict[str, Tuple[int, int]]:
    acc: Dict[str, List[int]] = defaultdict(lambda: [0, 0])
    for it in cands:
        acc[it.category][0] += 1
        acc[it.category][1] += it.size
    return {k: (v[0], v[1]) for k, v in acc.items()}


def print_candidates(cands: List[Item]) -> None:
    stats = summarize(cands)
    if not stats:
        out("  정리 후보가 없습니다. --days 를 줄이거나 --min-size 를 낮춰 보세요.")
        return
    for cat in CATEGORIES:
        if cat.key not in stats:
            continue
        count, size = stats[cat.key]
        tier = TIER_LABEL[cat.tier]
        paint = green if cat.tier == 1 else (yellow if cat.tier == 2 else red)
        out("  %s %s %s  %s" % (
            pad(cat.title, 30),
            pad("%s개" % format(count, ","), 9, right=True),
            pad(fmt_size(size), 10, right=True),
            paint("[%s]" % tier),
        ))
    out("  " + "─" * 62)
    out("  %s %s %s" % (
        pad("합계", 30),
        pad("%s개" % format(len(cands), ","), 9, right=True),
        pad(fmt_size(sum(i.size for i in cands)), 10, right=True),
    ))


def print_report(
    result: ScanResult, cands: List[Item], opts: Options, now: float, quota: Optional[int]
) -> None:
    width = term_width()
    total = sum(v[0] for v in result.usage.values())
    nfiles = sum(v[1] for v in result.usage.values())
    local = sum(v[2] for v in result.usage.values())

    out(bold("iCloud 정리 도우미 — 분석 결과") + dim("  (아무것도 지우지 않았습니다)"))
    out("  살펴본 곳   : %s" % result.base)
    for r in result.roots:
        if r.prefix:  # iCloud 에 동기화되는 홈 폴더의 데스크탑·문서
            out("                %s  (iCloud Drive 의 %s)" % (r.path, r.prefix))
    out("  전체        : 파일 %s개 · %s" % (format(nfiles, ","), bold(fmt_size(total))))
    out("  이 Mac 에 내려받아 둔 양 : %s · 클라우드에만 있는 양 : %s" % (fmt_size(local), fmt_size(total - local)))
    if quota is not None:
        out("  iCloud 남은 용량 : %s %s" % (bold(fmt_size(max(0, quota))), dim("(brctl 기준, 사진·백업 포함 전체 계정)")))
    if result.unsynced:
        out(dim("  iCloud 에 올라가지 않는 항목(.DS_Store, .nosync, .tmp 등) %d개는 계산에서 뺐습니다." % result.unsynced))

    heading("어디에 쓰고 있나")
    _table([(label, v[0], "%s개" % format(v[1], ",")) for (_, label), v in result.usage.items() if v[0]], limit=12)
    if not opts.include_app_data and any(k == "app" for k, _ in result.usage):
        out(dim("  ※ '앱:' 항목은 각 앱이 관리하는 데이터라 크기만 보여 줍니다. (--include-app-data 로 포함)"))

    drive = [i for i in result.items if i.origin != "trash"]
    by_top: Dict[str, int] = defaultdict(int)
    by_kind: Dict[str, List[int]] = defaultdict(lambda: [0, 0])
    buckets = [("최근 3개월", 90), ("3~12개월", 365), ("1~2년", 730), ("2~3년", 1095), ("3년 이상", None)]
    by_age: Dict[str, List[int]] = {name: [0, 0] for name, _ in buckets}
    for it in drive:
        first = it.rel.split("/", 1)[0]
        key = first if ("/" in it.rel or it.is_dir) else "(맨 위에 있는 파일들)"
        by_top[_CONTROL_RE.sub("?", it.container + "/" + key if it.origin == "app" else key)] += it.size
        by_kind[it.kind][0] += it.size
        by_kind[it.kind][1] += it.nfiles
        age_days = (now - it.last_used) / DAY
        for name, limit in buckets:
            if limit is None or age_days < limit:
                by_age[name][0] += it.size
                by_age[name][1] += it.nfiles
                break

    if by_top:
        heading("폴더별 (큰 순서)")
        _table([(k, v, "") for k, v in by_top.items()], limit=12)
        heading("파일 종류별")
        _table([(k, v[0], "%s개" % format(v[1], ",")) for k, v in by_kind.items()])
        heading("마지막으로 사용한 때")
        top = max(v[0] for v in by_age.values()) or 1
        for name, _ in buckets:
            size, count = by_age[name]
            out("  %s %s  %s %s" % (
                pad(name, 30), pad(fmt_size(size), 9, right=True),
                cyan(pad(_bar(size, top), 24)), dim("%s개" % format(count, ",")),
            ))
        heading("가장 큰 항목 %d개" % opts.top)
        out(dim("  %s  %s  %s  %s" % (pad("크기", 9, right=True), pad("마지막 사용", 10), pad("위치", 8), "경로")))
        for it in sorted(drive, key=lambda i: -i.size)[: opts.top]:
            out(item_line(None, it, width))

    heading("정리 후보")
    print_candidates(cands)
    for cat in CATEGORIES:
        members = [i for i in cands if i.category == cat.key]
        if not members:
            continue
        out()
        out("  %s %s" % (bold("[%s]" % cat.title), dim(cat.hint)))
        for it in members[:4]:
            out(item_line(None, it, width))
        if len(members) > 4:
            out(dim("      … 그 밖 %d개" % (len(members) - 4)))
    out()
    if any(i.shared is True for i in cands):
        out(yellow("  ※ [공유 중] 항목은 다른 사람에게서도 사라질 수 있어 자동으로 고르지 않습니다."))
    if any(i.shared is None for i in cands):
        out(yellow("  ※ 일부 항목은 공유 여부를 확인하지 못했습니다. 공유 폴더가 있다면 --exclude 로 빼 두세요."))
    if result.maybe_dups:
        save = sum(g[0].size * (len(g) - 1) for g in result.maybe_dups)
        out(dim("  참고: 크기·확장자가 같지만 내려받지 않아 내용을 비교하지 못한 묶음 %d개 (같다면 최대 %s)."
                % (len(result.maybe_dups), fmt_size(save))))
        for group in sorted(result.maybe_dups, key=lambda g: -g[0].size)[:5]:
            out(dim("    · %s × %d : %s" % (fmt_size(group[0].size), len(group),
                                            clip(" | ".join(i.rel for i in group), width - 30))))

    if opts.free:
        heading("목표: %s 확보" % fmt_size(opts.free))
        usable = [i for i in cands if i.shared is not True]
        for tier in (1, 2, 3):
            got = sum(i.size for i in usable if CATEGORY_BY_KEY[i.category].tier <= tier)
            mark_ = green("달성") if got >= opts.free else dim("부족")
            out("  %s %s  %s" % (pad("'%s' 등급까지 정리하면" % TIER_LABEL[tier], 32),
                                pad(fmt_size(got), 10, right=True), mark_))
        picked = [i for i in cands if i.selected]
        got = sum(i.size for i in picked)
        if got >= opts.free:
            out("  → 목표를 채울 만큼만 미리 골라 두었습니다: %d개 · %s" % (len(picked), fmt_size(got)))
        else:
            out(yellow("  → 후보를 전부 정리해도 %s 가 모자랍니다." % fmt_size(opts.free - got)))
            out("    --days 를 줄여 후보를 늘리거나, 사진·백업 쪽을 정리해야 합니다 (guide 명령 참고).")

    if result.errors:
        out()
        out(yellow("읽지 못한 곳 %d군데 (권한 문제일 수 있습니다):" % len(result.errors)))
        for line in result.errors[:5]:
            out(dim("  · " + clip(line, width - 6, tail=True)))


# ──────────────────────────────────────────────────────────────────────────
# plan 파일 (CSV)
# ──────────────────────────────────────────────────────────────────────────

PLAN_COLUMNS = ["선택", "분류", "크기", "마지막 사용", "위치", "공유", "이유", "경로", "bytes", "mtime", "폴더",
                "원본", "원본bytes", "원본mtime"]
_SELECT_MARKS = {"x", "o", "y", "yes", "1", "v", "✓", "삭제", "선택"}


def write_plan(path: str, cands: List[Item]) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    # BOM 을 붙여야 Excel/Numbers 가 한글을 제대로 읽는다.
    with open(path, "w", newline="", encoding="utf-8-sig", errors="surrogateescape") as fh:
        writer = csv.writer(fh)
        writer.writerow(PLAN_COLUMNS)
        for it in cands:
            writer.writerow([
                "x" if it.selected else "",
                it.category,
                fmt_size(it.size),
                fmt_date(it.last_used),
                "Mac" if it.local else "클라우드",
                {True: "공유", None: "모름"}.get(it.shared, ""),
                it.reason,
                it.path,
                it.size,
                int(it.mtime),
                (it.unit or "dir") if it.is_dir else "",
                it.keeper_path,
                it.keeper_size if it.keeper_path else "",
                int(it.keeper_mtime) if it.keeper_path else "",
            ])


def _plan_rows(path: str) -> List[Dict[str, str]]:
    try:
        with open(path, "rb") as fh:
            data = fh.read()
    except OSError as err:
        raise CleanerError("plan 파일을 열 수 없습니다: %s" % (err.strerror or err))
    if data[:2] in (b"\xff\xfe", b"\xfe\xff") or b"\x00" in data:
        raise CleanerError("plan 파일이 CSV 가 아닌 형식(UTF-16 등)으로 저장되어 있습니다. 'CSV UTF-8' 로 저장해 주세요.")
    # 우리가 쓴 파일에는 BOM 이 있다. Excel 에서 일반 CSV 로 다시 저장하면 CP949 가 될 수 있다.
    # 깨진 파일 이름(surrogateescape)까지 살려서 읽는 것은 마지막에 시도한다.
    if data.startswith(b"\xef\xbb\xbf"):
        tries = [("utf-8-sig", "surrogateescape")]
    else:
        tries = [("utf-8", "strict"), ("cp949", "strict"), ("utf-8", "surrogateescape")]
    for enc, errors in tries:
        try:
            reader = csv.DictReader(io.StringIO(data.decode(enc, errors), newline=""))
            rows = list(reader)
        except (UnicodeDecodeError, csv.Error):
            continue
        fields = reader.fieldnames or []
        if "선택" in fields and "경로" in fields:  # 글자가 깨진 채 읽혔다면 열 이름이 맞지 않는다
            return rows
    raise CleanerError("plan 파일을 읽을 수 없습니다. '선택'·'경로' 열이 있는 UTF-8 CSV 여야 합니다.")


def _plan_number(text: Optional[str]) -> float:
    value = float((text or "").strip())
    if not 0 <= value < 1e15:  # NaN 도 여기서 걸린다
        raise ValueError(text)
    return value


def read_plan(path: str) -> List[Item]:
    """plan 파일에서 '선택' 칸이 채워진 줄만 읽는다."""
    items: List[Item] = []
    for row in _plan_rows(path):
        if (row.get("선택") or "").strip().lower() not in _SELECT_MARKS:
            continue
        p = row.get("경로") or ""  # 이름 앞뒤의 공백도 이름의 일부다. 다듬지 않는다.
        if not p.strip():
            continue
        problem = ""
        try:
            size, mtime = int(_plan_number(row.get("bytes"))), _plan_number(row.get("mtime"))
        except ValueError:
            # 크기·수정시각을 모르면 '스캔한 뒤에 바뀌었는지' 확인할 수 없다. 확인 없이 지우지 않는다.
            size, mtime = -1, -1.0
            problem = "plan 의 bytes·mtime 값을 읽을 수 없음 (다시 scan 하세요)"
        keeper = row.get("원본") or ""
        ksize, kmtime = -1, -1.0
        if keeper.strip():
            try:
                ksize, kmtime = int(_plan_number(row.get("원본bytes"))), _plan_number(row.get("원본mtime"))
            except ValueError:
                problem = problem or "plan 의 원본 정보를 읽을 수 없음 (다시 scan 하세요)"
        shared = {"공유": True, "모름": None}.get((row.get("공유") or "").strip(), False)
        unit = (row.get("폴더") or "").strip()
        items.append(Item(
            path=p, container="", rel=nfc(os.path.basename(p)), size=size, mtime=mtime,
            last_used=mtime, local=(row.get("위치") or "").strip() != "클라우드",
            is_dir=bool(unit), unit="" if unit == "dir" else unit,
            category=(row.get("분류") or "").strip(), reason=row.get("이유") or "",
            selected=True, shared=shared,
            keeper_path=keeper if keeper.strip() else "", keeper_size=ksize, keeper_mtime=kmtime,
            problem=problem,
        ))
    return items


# ──────────────────────────────────────────────────────────────────────────
# 실행 (휴지통 / 보관 / 삭제)
# ──────────────────────────────────────────────────────────────────────────

ACTION_LABEL = {"trash": "휴지통으로 이동", "archive": "다른 곳에 보관 후 iCloud 에서 삭제", "delete": "바로 삭제"}
ACTION_SHORT = {"trash": "휴지통", "archive": "보관", "delete": "삭제"}


@dataclass
class Outcome:
    path: str
    size: int
    action: str
    ok: bool
    message: str = ""
    dest: str = ""


def _inside(path: str, root: str) -> bool:
    return path.startswith(root.rstrip(os.sep) + os.sep)


def _real_target(path: str) -> str:
    """항목 자체는 따라가지 않고(심볼릭 링크 보호) 부모 폴더만 실제 경로로 푼다."""
    return os.path.join(os.path.realpath(os.path.dirname(path)), os.path.basename(path))


def protected_paths(base: str, roots: List[Root]) -> Set[str]:
    keep = {os.path.realpath(base)}
    for r in roots:
        real = real_root(r)
        keep.add(real)
        if r.kind == "drive":
            keep.update(os.path.join(real, n) for n in ("Desktop", "Documents", "Downloads"))
    return keep


def current_size(path: str, opts: Options, unit: str = "") -> Tuple[int, float, bool, bool]:
    """지금의 (크기, 수정시각, 폴더인지, 통째로 지우면 안 되는지). 스캔 때와 같은 방식으로 센다."""
    st = os.lstat(path)
    if stat.S_ISDIR(st.st_mode):
        agg, _ = aggregate(path, opts, [], extract_devcache=(unit == "project"))
        return agg.size, agg.mtime, True, agg.blocked
    if is_stub_name(os.path.basename(path)):
        info = parse_icloud_stub(path, st)
        if info:
            return info[1], st.st_mtime, False, False
    return st.st_size, st.st_mtime, False, False


def _same_file(a: str, b: str) -> bool:
    try:
        return os.path.samefile(a, b)
    except OSError:
        return False


def check_keeper(item: Item) -> Optional[str]:
    """중복 파일을 지우기 직전에, 남겨 둘 원본이 스캔 때 그대로 있는지 확인한다."""
    if not item.keeper_path or item.keeper_size < 0:
        return "남길 원본 정보가 없음 (다시 scan 하세요)"
    try:
        st = os.lstat(item.keeper_path)
    except OSError:
        return "남길 원본이 없어짐 → 지우지 않음"
    if (not stat.S_ISREG(st.st_mode) or st.st_size != item.keeper_size
            or int(st.st_mtime) != int(item.keeper_mtime)):
        return "남길 원본이 바뀜 → 지우지 않음 (다시 scan 하세요)"
    if _same_file(item.keeper_path, item.path):
        return "남길 원본과 같은 파일"
    return None


def check_entry(
    item: Item, roots: List[Root], opts: Options, protected: Set[str]
) -> Optional[str]:
    """지워도 되는 항목인지 마지막으로 확인한다. 문제가 있으면 이유를 돌려준다."""
    if item.problem:
        return item.problem
    if not os.path.isabs(item.path):
        return "절대 경로가 아님"
    path = item.path.rstrip(os.sep)
    if os.path.basename(path) in ("", ".", ".."):
        return "잘못된 경로"  # '폴더/..' 처럼 다른 곳을 가리키는 경로는 받지 않는다
    item.path = path
    if not os.path.lexists(path):
        return "이미 없음"
    if os.path.islink(path):
        return "심볼릭 링크는 건드리지 않음"
    target = _real_target(path)
    root = _root_of(path, roots)
    if root is None:
        return "iCloud 폴더 밖의 경로"
    # 글자만 비교하면 대소문자·자모 분리 차이로 빠져나갈 수 있어 실제로 같은 폴더인지 본다.
    if os.path.basename(target) == ".Trash" or any(_same_file(path, keep) for keep in protected):
        return "기본 폴더는 지우지 않음"
    try:
        size, mtime, is_dir, blocked = current_size(path, opts, item.unit)
    except OSError as err:
        return "읽을 수 없음: %s" % (err.strerror or err)
    if size != item.size:
        return "스캔한 뒤에 내용이 바뀜 (다시 scan 하세요)"
    if int(mtime) != int(item.mtime):
        return "스캔한 뒤에 수정됨 (다시 scan 하세요)"
    # 스캔 때와 같은 기준: 다시 만들 수 있는 폴더와 이미 휴지통에 있는 것만 예외.
    if blocked and item.unit not in ("devcache", "junkdir") and root.kind != "trash":
        return "안을 다 확인할 수 없거나 이 Mac 에만 있는 내용(.nosync·tmp)이 들어 있음"
    if item.category == "duplicate" or item.keeper_path:
        why = check_keeper(item)
        if why:
            return why
    item.is_dir = is_dir
    return None


def check_archive_dir(archive_dir: str, base: str, roots: List[Root]) -> str:
    dest = os.path.abspath(os.path.expanduser(archive_dir))
    real = os.path.realpath(dest)
    base_real = os.path.realpath(base)
    inside_root = any(real == real_root(r) or _inside(real, real_root(r)) for r in roots)
    if real == base_real or _inside(real, base_real) or inside_root:
        raise CleanerError("보관 폴더가 iCloud 안에 있습니다. iCloud 밖(예: 외장 디스크)을 지정하세요: %s" % dest)
    for r in roots:
        if r.kind != "drive" or r.path != os.path.join(MOBILE_DOCS, CLOUD_DOCS):
            continue
        for name in ("Desktop", "Documents"):
            synced = os.path.isdir(os.path.join(r.path, name))
            home_dir = os.path.realpath(os.path.join(HOME, name))
            if synced and (real == home_dir or _inside(real, home_dir)):
                raise CleanerError(
                    "~/%s 는 iCloud 에 동기화되고 있어 보관 장소로 쓸 수 없습니다. 다른 폴더를 지정하세요." % name
                )
    return dest


def _unique_dest(path: str) -> str:
    if not os.path.lexists(path):
        return path
    stem, ext = os.path.splitext(path)
    n = 2
    while os.path.lexists("%s (%d)%s" % (stem, n, ext)):
        n += 1
    return "%s (%d)%s" % (stem, n, ext)


def _download_legacy_stub(stub_path: str, timeout: int = 600) -> Optional[str]:
    """구형 '.이름.icloud' 자리표시 파일의 실제 파일을 내려받는다."""
    info = parse_icloud_stub(stub_path)
    if not info:
        return None
    real = os.path.join(os.path.dirname(stub_path), info[0])  # 이름에 '/' 가 없음은 위에서 확인했다
    try:
        subprocess.run(["brctl", "download", real], capture_output=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return None
    deadline = time.time() + timeout
    while time.time() < deadline:
        if os.path.isfile(real) and os.path.getsize(real) == info[1]:
            return real
        time.sleep(2)
    return None


def _remove(path: str) -> None:
    if os.path.isdir(path) and not os.path.islink(path):
        shutil.rmtree(path)
    else:
        os.remove(path)


def _copy_file(src: str, dst: str) -> None:
    shutil.copyfile(src, dst)  # 클라우드에만 있는 내용은 읽는 순간 macOS 가 내려받는다
    try:
        shutil.copystat(src, dst)
    except OSError:
        pass  # 날짜·플래그를 못 옮겨도 내용은 온전하다


def _copy_tree(src: str, dst: str) -> None:
    os.makedirs(dst)
    with os.scandir(src) as it:
        entries = list(it)
    for e in entries:
        target = os.path.join(dst, e.name)
        if e.is_symlink():
            os.symlink(os.readlink(e.path), target)
        elif e.is_dir(follow_symlinks=False):
            _copy_tree(e.path, target)
        else:
            _copy_file(e.path, target)
    try:
        shutil.copystat(src, dst)
    except OSError:
        pass


DITTO = "/usr/bin/ditto"


def _copy_item(src: str, dst: str) -> None:
    """파일이나 폴더를 dst(아직 없는 경로)로 복사한다.

    macOS 에서는 ditto 를 쓴다. Finder 태그·메모 같은 확장 속성과 리소스 포크까지 옮겨 준다.
    """
    if IS_MAC and os.path.exists(DITTO):
        proc = subprocess.run([DITTO, src, dst], capture_output=True, text=True, errors="replace")
        if proc.returncode != 0:
            lines = (proc.stderr or "").strip().splitlines()
            raise OSError("복사 실패: %s" % (lines[-1] if lines else "ditto 오류 %d" % proc.returncode))
    elif os.path.isdir(src):
        _copy_tree(src, dst)
    else:
        _copy_file(src, dst)


def _tree_facts(path: str) -> Tuple[int, int, bool]:
    """(실제 바이트 합, 파일 수, 구형 자리표시 파일이 있는지). 보관 복사본을 확인할 때 쓴다.

    자리표시 파일을 '실제 크기'로 환산하지 않고 디스크에 있는 그대로 센다.
    '._이름' 은 macOS 가 다른 형식의 디스크에 속성을 적어 두는 파일이라 세지 않는다.
    """
    st = os.lstat(path)
    if not stat.S_ISDIR(st.st_mode):
        return st.st_size, 1, False
    total, count, stubs = 0, 0, False
    stack = [path]
    while stack:
        with os.scandir(stack.pop()) as it:
            entries = list(it)
        for e in entries:
            if e.is_symlink():
                continue
            if e.is_dir(follow_symlinks=False):
                stack.append(e.path)
                continue
            if e.name.startswith("._"):
                continue
            est = e.stat(follow_symlinks=False)
            if not stat.S_ISREG(est.st_mode):
                continue
            total += est.st_size
            count += 1
            if is_stub_name(e.name) and parse_icloud_stub(e.path, est):
                stubs = True
    return total, count, stubs


def _archive_one(item: Item, dest_root: str, root: Root, opts: Options) -> str:
    """복사 → 크기 확인 → 원본 삭제. 복사본 경로를 돌려준다."""
    src = item.path
    if item.legacy_stub or is_stub_name(os.path.basename(src)):
        real = _download_legacy_stub(src)
        if not real:
            raise OSError("iCloud 에서 내려받지 못했습니다")
        src = real
    before = _tree_facts(src)
    if before[2]:
        # 자리표시 파일만 복사하고 원본을 지우면 실제 내용은 어디에도 남지 않는다.
        raise OSError("내려받지 않은 구형(.icloud) 항목이 들어 있어 보관할 수 없음 → Finder 에서 먼저 내려받으세요")
    rel = os.path.relpath(_real_target(src), real_root(root))
    if rel == os.pardir or rel.startswith(os.pardir + os.sep):
        raise OSError("보관 위치를 정할 수 없습니다")
    dest = _unique_dest(os.path.join(dest_root, root.label.replace("/", "_").replace(":", ""), root.prefix, rel))
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    try:
        _copy_item(src, dest)
        if _tree_facts(dest)[:2] != before[:2] or _tree_facts(src)[:2] != before[:2]:
            raise OSError("복사본이 원본과 다릅니다 (복사하는 동안 바뀌었을 수 있음)")
    except BaseException:
        # 실패하거나 중간에 멈추면(Ctrl-C 포함) 반쪽짜리 복사본을 치우고 원본은 그대로 둔다.
        if os.path.lexists(dest):
            _remove(dest)
        raise
    try:
        _remove(src)
    except OSError as err:
        left = OSError("복사본은 만들었지만 원본을 다 지우지 못함: %s" % (err.strerror or err))
        left.dest = dest  # type: ignore[attr-defined]
        raise left
    return dest


def _root_of(path: str, roots: List[Root]) -> Optional[Root]:
    target = _real_target(path)
    best: Optional[Root] = None
    for r in roots:
        real = real_root(r)
        if _inside(target, real) and (best is None or len(real) > len(real_root(best))):
            best = r
    return best


def execute(
    entries: List[Item],
    action: str,
    base: str,
    roots: List[Root],
    opts: Options,
    archive_dir: Optional[str] = None,
    dry_run: bool = False,
    include_shared: bool = False,
    log_path: Optional[str] = None,
) -> List[Outcome]:
    """선택된 항목을 처리한다.

    - 안쪽 경로부터 처리해서 폴더와 그 안의 항목이 함께 선택되어도 안전하다.
    - 검사는 각 항목을 처리하기 '직전'에 한다. 보관처럼 오래 걸리는 작업 도중에 바뀐 파일도 걸러진다.
    """
    outcomes: List[Outcome] = []
    protected = protected_paths(base, roots)

    def act_for(it: Item) -> str:
        # 이미 iCloud 휴지통에 있는 것은 '휴지통으로 이동' 대신 그 자리에서 지운다.
        # plan 파일의 '분류' 글자가 아니라 실제 위치로 판단한다.
        root = _root_of(it.path, roots)
        return "delete" if (action == "trash" and root is not None and root.kind == "trash") else action

    plan = [(it, act_for(it)) for it in sorted(entries, key=lambda i: (-i.path.count(os.sep), i.path))]
    chosen_paths = {it.path.rstrip(os.sep) for it in entries}
    log_file = []
    log_broken = []

    def record(o: Outcome) -> None:
        outcomes.append(o)
        if not log_path or dry_run or log_broken:
            return
        try:
            if not log_file:
                os.makedirs(os.path.dirname(os.path.abspath(log_path)), exist_ok=True)
                log_file.append(open(log_path, "a", encoding="utf-8", errors="surrogateescape"))
            log_file[0].write(json.dumps({"time": time.strftime("%Y-%m-%d %H:%M:%S"), **o.__dict__}, ensure_ascii=False) + "\n")
            log_file[0].flush()
        except OSError as err:
            # 기록을 못 남겨도 진행 중인 작업을 반쯤 한 채로 멈추지는 않는다.
            log_broken.append(True)
            sys.stderr.write(safe_text("\n경고: 기록 파일에 쓰지 못했습니다 (%s)\n" % (err.strerror or err)))

    def keeper_doomed(it: Item) -> bool:
        probe = it.keeper_path.rstrip(os.sep)
        while len(probe) > 1:
            if probe in chosen_paths:
                return True
            probe = os.path.dirname(probe)
        return False

    def ready(it: Item, act: str) -> bool:
        why = check_entry(it, roots, opts, protected)
        if why is None and it.keeper_path and keeper_doomed(it):
            why = "남길 원본도 함께 선택되어 있음 → 지우지 않음"
        if why is None and it.shared is True and not include_shared:
            why = "다른 사람과 공유 중 (--include-shared 로만 처리)"
        if why is None and act == "trash" and (it.legacy_stub or it.path.endswith(".icloud")):
            why = "내려받지 않은 구형(.icloud) 항목은 휴지통 이동 불가 → archive 또는 delete 사용"
        if why:
            record(Outcome(it.path, max(0, it.size), act, False, why))
        return why is None

    prog = Progress(ACTION_LABEL.get(action, action))
    try:
        if dry_run:
            for it, act in plan:
                if ready(it, act):
                    record(Outcome(it.path, it.size, act, True, "미리보기"))
            return outcomes

        to_trash = [it for it, act in plan if act == "trash"]
        for start in range(0, len(to_trash), TRASH_BATCH):
            batch = [it for it in to_trash[start : start + TRASH_BATCH] if ready(it, "trash")]
            if not batch:
                continue
            failed = finder_trash([it.path for it in batch])
            for it in batch:
                record(Outcome(it.path, it.size, "trash", it.path not in failed, failed.get(it.path, "")))
                prog.tick()
            if len(failed) == len(batch) and any("1743" in m for m in failed.values()):
                # 권한이 없으면 나머지도 전부 실패한다. 헛되이 반복하지 않는다.
                for it in to_trash[start + TRASH_BATCH :]:
                    record(Outcome(it.path, max(0, it.size), "trash", False, "Finder 제어 권한 없음"))
                break

        order = plan
        if action == "archive":
            # 보관은 바깥쪽 폴더부터: 프로젝트와 그 안의 캐시 폴더를 함께 고르면 한 덩어리로 옮겨진다.
            order = sorted(plan, key=lambda pa: (pa[0].path.count(os.sep), pa[0].path))
        moved: List[Tuple[str, str, str]] = []  # 통째로 보관한 폴더: (원래 경로, 복사본, 종류)
        for it, act in order:
            if act == "trash":
                continue
            if act == "archive":
                parent = next((m for m in moved if it.path.startswith(m[0] + os.sep)), None)
                if parent:
                    # 프로젝트의 크기에는 따로 떼어 낸 캐시가 빠져 있으므로 여기서 더한다.
                    size = max(0, it.size) if parent[2] == "project" else 0
                    inner = os.path.join(parent[1], os.path.relpath(it.path, parent[0]))
                    record(Outcome(it.path, size, act, True, "상위 폴더와 함께 보관됨", dest=inner))
                    continue
            if not ready(it, act):
                continue
            try:
                if act == "delete":
                    _remove(it.path)
                    record(Outcome(it.path, it.size, act, True))
                else:
                    root = _root_of(it.path, roots)
                    if root is None or not archive_dir:
                        raise OSError("보관 위치를 정할 수 없습니다")
                    dest = _archive_one(it, archive_dir, root, opts)
                    record(Outcome(it.path, it.size, act, True, dest=dest))
                    if it.is_dir:
                        moved.append((it.path, dest, it.unit))
            except OSError as err:
                record(Outcome(it.path, it.size, act, False, str(err.strerror or err),
                               dest=getattr(err, "dest", "")))
            prog.tick()
    finally:
        prog.done()
        for fh in log_file:
            fh.close()
    return outcomes


def print_outcomes(
    outcomes: List[Outcome], action: str, dry_run: bool, log_path: Optional[str], archive_dir: Optional[str] = None
) -> None:
    done = [o for o in outcomes if o.ok]
    failed = [o for o in outcomes if not o.ok]
    width = term_width()
    out()
    if dry_run:
        out(bold("미리보기 — 실제로는 아무것도 바꾸지 않았습니다"))
        for o in done[:30]:
            out("  %s  %s  %s" % (pad(fmt_size(o.size), 9, right=True), pad(ACTION_SHORT[o.action], 6),
                                  clip(o.path, width - 26, tail=True)))
        if len(done) > 30:
            out(dim("  … 그 밖 %d개" % (len(done) - 30)))
        out("  처리될 항목: %d개 · %s" % (len(done), fmt_size(sum(o.size for o in done))))
    else:
        out(bold("완료: %d개 · %s" % (len(done), fmt_size(sum(o.size for o in done)))))
    if failed:
        out(yellow("건너뛴 항목 %d개:" % len(failed)))
        reasons: Dict[str, List[Outcome]] = defaultdict(list)
        for o in failed:
            reasons[o.message].append(o)
        for why, group in reasons.items():
            out("  · %s — %d개" % (why, len(group)))
            for o in group[:3]:
                out(dim("      " + clip(o.path, width - 8, tail=True)))
                if o.dest:
                    out(dim("        복사본: " + clip(o.dest, width - 18, tail=True)))
        if any("1743" in o.message or "권한" in o.message for o in failed):
            out(yellow("  ↳ 시스템 설정 → 개인정보 보호 및 보안 → 자동화 에서 터미널이 Finder 를 제어하도록 허용하세요."))
    if dry_run or not done:
        return
    if log_path:
        out(dim("기록: %s" % log_path))
    out()
    if any(o.action == "trash" for o in done):
        out("다음 할 일")
        out("  · Finder 휴지통에서 확인한 뒤 " + bold("휴지통을 비워야") + " iCloud 용량이 늘어납니다.")
        out("  · 비우기 전에는 휴지통에서 '되돌려 놓기'로 원래 자리에 복구할 수 있습니다.")
    else:
        out("참고")
        out("  · 지운 파일은 보통 30일 동안 iCloud.com → Drive → '최근 삭제된 항목'에서 복구할 수 있습니다.")
        out("  · 용량이 바로 늘지 않으면 그곳에서 완전히 삭제하세요. 반영에 몇 분 걸릴 수 있습니다.")
    if archive_dir and any(o.dest for o in done):
        out("  · 보관한 곳: %s" % archive_dir)


# ──────────────────────────────────────────────────────────────────────────
# 명령
# ──────────────────────────────────────────────────────────────────────────


def _stamp() -> str:
    return time.strftime("%Y%m%d-%H%M%S")


_HANGUL_KEYS = {"ㅛ": "y", "ㅜ": "n", "ㅁ": "a", "ㅔ": "p", "ㅣ": "l", "ㅂ": "q", "ㅛㄷㄴ": "yes", "예": "y", "네": "y"}


def _ask(prompt: str) -> str:
    try:
        return input(prompt).strip()
    except EOFError:
        return "q"


def _ask_key(prompt: str) -> str:
    """한 글자 선택지. 한글 자판 상태로 눌러도(y → ㅛ) 알아듣는다."""
    answer = _ask(prompt).lower()
    return _HANGUL_KEYS.get(answer, answer)


def _typed_path(text: str) -> str:
    """터미널에 폴더를 끌어다 놓으면 'My\\ Disk' 처럼 들어온다. 따옴표·역슬래시를 풀어 준다."""
    try:
        parts = shlex.split(text)
    except ValueError:
        return text
    return parts[0] if len(parts) == 1 else text


def parse_picks(text: str, count: int) -> List[int]:
    """'1,3-5' → [0, 2, 3, 4]. 범위를 벗어난 번호는 버린다."""
    picks: List[int] = []
    for part in re.split(r"[,\s]+", text.strip()):
        m = re.fullmatch(r"(\d+)(?:-(\d+))?", part)
        if not m:
            continue
        lo = int(m.group(1))
        hi = int(m.group(2) or lo)
        picks.extend(n - 1 for n in range(min(lo, hi), max(lo, hi) + 1) if 1 <= n <= count)
    return sorted(set(picks))


def cmd_scan(args: argparse.Namespace, opts: Options) -> int:
    result, cands, now = prepare(opts)
    preselect(cands, opts.free)
    print_report(result, cands, opts, now, icloud_quota_remaining())

    plan = None
    if not args.no_plan and cands:
        plan = args.plan or os.path.join(args.out_dir, "plan-%s.csv" % _stamp())
        try:
            write_plan(plan, cands)
        except OSError as err:
            out(yellow("\nplan 파일을 쓰지 못했습니다 (%s): %s" % (err.strerror or err, plan)))
            out(yellow("  --out-dir 또는 --plan 으로 쓸 수 있는 곳을 지정하세요."))
            plan = None
    me = "python3 " + (sys.argv[0] or "icloud_cleaner.py")
    heading("다음 단계")
    if not cands:
        out("  정리할 후보가 없습니다.")
    else:
        out("  1) 대화형으로 골라서 정리 :  %s clean" % me)
        if plan:
            out("  2) 목록을 직접 고친 뒤 정리:  open '%s'" % plan)
            out("     ('선택' 칸에 x 가 있는 줄만 처리됩니다)   %s apply '%s'" % (me, plan))
    out("  ※ 사진·기기 백업·메시지는 이 도구가 건드리지 않습니다 →  %s guide" % me)
    return 0


def _choose_category(
    cat: Category, items: List[Item], remaining: Optional[int], expand=None
) -> Optional[List[Item]]:
    """한 분류에서 무엇을 고를지 묻는다. None 이면 전체 중단."""
    width = term_width()
    items = list(items)
    show_head = True
    while True:
        usable = [i for i in items if i.shared is not True]
        suggestion: List[Item] = usable
        if remaining is not None:
            suggestion, acc = [], 0
            for it in usable:
                if acc >= remaining:
                    break
                suggestion.append(it)
                acc += it.size
        if show_head:
            out()
            out(bold("▶ %s" % cat.title) + "  %d개 · %s  [%s]" % (
                len(items), fmt_size(sum(i.size for i in items)), TIER_LABEL[cat.tier]))
            out(dim("  " + cat.hint))
            for n, it in enumerate(items[:8], 1):
                out(item_line(n, it, width))
            if len(items) > 8:
                out(dim("        … 그 밖 %d개 (l 을 누르면 전부 보입니다)" % (len(items) - 8)))
            show_head = False
        if len(suggestion) < len(usable):
            hint = "[y] 목표에 필요한 위쪽 %d개(%s)  [a] 전부  " % (
                len(suggestion), fmt_size(sum(i.size for i in suggestion)))
        else:
            hint = "[y] 전부 선택  "
        hint += "[p] 번호로 고르기  [l] 목록  "
        can_expand = expand is not None and any(i.unit == "folder" for i in items)
        if can_expand:
            hint += "[e] 폴더 펼치기  "
        answer = _ask_key("  " + hint + "[n] 건너뛰기  [q] 그만 고르기: ")
        if answer in ("y", "yes"):
            return suggestion
        if answer == "a":
            return usable
        if answer in ("n", ""):
            return []
        if answer == "q":
            return None
        if answer == "l":
            for n, it in enumerate(items, 1):
                out(item_line(n, it, width) + (dim("  ← " + it.reason) if cat.key == "duplicate" else ""))
        elif answer == "p":
            picks = parse_picks(_ask("  고를 번호 (예: 1-5,8): "), len(items))
            chosen = [items[i] for i in picks if items[i].shared is not True]
            out("  → %d개 · %s 선택" % (len(chosen), fmt_size(sum(i.size for i in chosen))))
            return chosen
        elif answer == "e" and can_expand:
            picks = parse_picks(_ask("  펼칠 폴더 번호: "), len(items))
            if picks and items[picks[0]].unit == "folder":
                children = expand(items[picks[0]])
                if children:
                    out(dim("  → %d개로 펼쳤습니다 (--min-size 보다 작은 것은 목록에서 빠집니다)" % len(children)))
                    items[picks[0] : picks[0] + 1] = children
                    show_head = True
                else:
                    out(dim("  → 더 펼칠 것이 없습니다 (안의 항목이 모두 작습니다)"))


def cmd_clean(args: argparse.Namespace, opts: Options) -> int:
    if not sys.stdin.isatty():
        raise CleanerError("clean 은 터미널에서 직접 실행해야 합니다. (자동 실행은 scan → apply 를 쓰세요)")
    result, cands, now = prepare(opts)
    total = sum(v[0] for v in result.usage.values())
    out(bold("iCloud 정리 도우미") + "  — iCloud Drive 전체 %s" % fmt_size(total))
    quota = icloud_quota_remaining()
    if quota is not None:
        out("  iCloud 남은 용량: %s" % fmt_size(max(0, quota)))
    heading("정리 후보")
    print_candidates(cands)
    if not cands:
        return 0
    if any(i.shared is None for i in cands):
        out(yellow("  ※ 공유 여부를 확인하지 못한 항목이 있습니다. 다른 사람과 공유 중인 폴더는 고르지 마세요."))

    target = opts.free
    if target is None:
        answer = _ask("\n얼마나 확보할까요? (예: 10GB · 그냥 엔터 = 목표 없이 분류별로 고르기): ")
        if answer == "q":
            return 0
        if answer:
            try:
                target = parse_size(answer, default_unit="g")
            except ValueError as err:
                out(yellow("  %s → 목표 없이 진행합니다." % err))

    chosen: List[Item] = []
    for cat in CATEGORIES:
        items = [i for i in cands if i.category == cat.key]
        if not items:
            continue
        got = sum(i.size for i in chosen)
        if target is not None and got >= target:
            out(green("\n목표 %s 를 채웠습니다 (%s). 나머지 분류는 건너뜁니다." % (fmt_size(target), fmt_size(got))))
            break
        picked = _choose_category(cat, items, None if target is None else target - got,
                                  expand=lambda folder: expand_folder(folder, result, opts, now))
        if picked is None:
            break
        chosen.extend(picked)

    if not chosen:
        out("\n고른 항목이 없어 아무것도 하지 않았습니다.")
        return 0

    heading("선택 요약")
    print_candidates(chosen)
    if target is not None and sum(i.size for i in chosen) < target:
        out(yellow("  목표 %s 에는 %s 가 모자랍니다." % (
            fmt_size(target), fmt_size(target - sum(i.size for i in chosen)))))

    action = args.action
    if not action:
        out()
        out("어떻게 처리할까요?")
        out("  1) 휴지통으로 이동  — 휴지통에서 되돌릴 수 있습니다. 휴지통을 비워야 용량이 늘어납니다 (추천)")
        out("  2) 다른 곳에 보관   — 외장 디스크 등에 복사하고 확인한 뒤 iCloud 에서 지웁니다")
        out("  3) 바로 삭제        — 휴지통을 거치지 않습니다")
        action = {"1": "trash", "2": "archive", "3": "delete"}.get(_ask("번호 (그 밖 = 취소): "))
        if not action:
            out("취소했습니다.")
            return 0
    archive_dir = None
    if action == "archive":
        default = os.path.join(args.out_dir, "archive")
        archive_dir = args.archive_dir or _typed_path(_ask("보관할 폴더 (엔터 = %s): " % default)) or default
    return _run(chosen, action, archive_dir, args, opts, result.base, result.roots, confirm=True)


def _run(
    chosen: List[Item],
    action: str,
    archive_dir: Optional[str],
    args: argparse.Namespace,
    opts: Options,
    base: str,
    roots: List[Root],
    confirm: bool,
) -> int:
    if action == "trash" and not IS_MAC:
        raise CleanerError("휴지통 이동은 macOS 에서만 됩니다. --action archive 또는 delete 를 쓰세요.")
    total = sum(max(0, i.size) for i in chosen)
    if action == "archive":
        archive_dir = os.path.join(check_archive_dir(archive_dir or os.path.join(args.out_dir, "archive"), base, roots), _stamp())
        if not args.dry_run:
            probe = os.path.dirname(archive_dir)
            try:
                os.makedirs(probe, exist_ok=True)
                free = shutil.disk_usage(probe).free
            except OSError as err:
                raise CleanerError("보관 폴더를 쓸 수 없습니다 (%s): %s" % (err.strerror or err, probe))
            if free < total * 1.05 + 10**8:
                raise CleanerError("보관할 곳의 빈 공간이 모자랍니다: 필요 %s, 남은 공간 %s" % (fmt_size(total), fmt_size(free)))
            cloud_only = [i.size for i in chosen if not i.local]
            if cloud_only:
                local_free = shutil.disk_usage(base).free
                if local_free < max(cloud_only) + 10**9:
                    raise CleanerError(
                        "내려받을 공간이 모자랍니다. 클라우드에만 있는 파일은 먼저 이 Mac 에 내려받아야 보관할 수 있습니다 "
                        "(가장 큰 파일 %s, 내장 디스크 남은 공간 %s)." % (fmt_size(max(cloud_only)), fmt_size(local_free)))
    shared = [i for i in chosen if i.shared is True]
    unknown = [i for i in chosen if i.shared is None]
    include_shared = bool(getattr(args, "include_shared", False))

    out()
    out("처리 방법 : %s%s" % (bold(ACTION_LABEL[action]), "  (미리보기)" if args.dry_run else ""))
    out("대상      : %d개 · %s" % (len(chosen), fmt_size(total)))
    if archive_dir:
        out("보관 위치 : %s" % archive_dir)
    in_trash = [i for i in chosen if getattr(_root_of(i.path, roots), "kind", "") == "trash"]
    if in_trash and action == "trash":
        out("이미 휴지통에 있는 %d개는 완전히 삭제합니다 (휴지통에서 그 항목만 비우는 것과 같습니다)." % len(in_trash))
    if shared and not include_shared:
        out(yellow("공유 중인 %d개는 건너뜁니다." % len(shared)))
    if unknown:
        out(yellow("공유 여부를 확인하지 못한 항목 %d개가 들어 있습니다. 공유 폴더 안의 파일을 지우면 상대방에게서도 사라집니다." % len(unknown)))
    if confirm and not args.dry_run:
        word = "delete" if action == "delete" else "yes"
        if action == "delete":
            out(red("휴지통을 거치지 않고 지웁니다."))
        if _ask_key("진행하려면 %s 를 입력하세요: " % word) != word:
            out("취소했습니다. 아무것도 바꾸지 않았습니다.")
            return 0

    log_path = os.path.join(args.out_dir, "logs", "run-%s.jsonl" % _stamp())
    if not args.dry_run:
        # 무엇을 지웠는지 적어 둘 수 없다면 시작하지 않는다.
        log_dir = os.path.dirname(log_path)
        try:
            os.makedirs(log_dir, exist_ok=True)
        except OSError as err:
            raise CleanerError("기록 폴더를 만들 수 없습니다 (%s): %s\n  --out-dir 로 쓸 수 있는 곳을 지정하세요."
                               % (err.strerror or err, log_dir))
        if not os.access(log_dir, os.W_OK):
            raise CleanerError("기록 폴더에 쓸 수 없습니다: %s\n  --out-dir 로 쓸 수 있는 곳을 지정하세요." % log_dir)
    outcomes: List[Outcome] = []
    try:
        outcomes = execute(chosen, action, base, roots, opts, archive_dir=archive_dir,
                           dry_run=args.dry_run, include_shared=include_shared, log_path=log_path)
    except KeyboardInterrupt:
        out(yellow("\n중간에 멈췄습니다. 이미 처리한 항목은 기록 파일에 남아 있습니다: %s" % log_path))
        return 130
    print_outcomes(outcomes, action, args.dry_run, log_path, archive_dir)
    return 0 if all(o.ok for o in outcomes) else 2


def cmd_apply(args: argparse.Namespace, opts: Options) -> int:
    chosen = read_plan(args.plan)
    if not chosen:
        out("plan 파일에 선택된 줄이 없습니다. ('선택' 칸에 x 를 넣은 줄만 처리합니다)")
        return 0
    base, roots = discover_roots(opts.root)
    confirm = not args.yes
    if confirm and not args.dry_run and not sys.stdin.isatty():
        raise CleanerError("확인 입력을 받을 수 없습니다. 자동 실행이라면 --yes 를 붙이세요.")
    return _run(chosen, args.action, args.archive_dir, args, opts, base, roots, confirm=confirm)


GUIDE = """
iCloud 용량은 iCloud Drive(파일) 말고도 사진, 기기 백업, 메시지, 메일이 함께 씁니다.
이 도구가 자동으로 정리하는 것은 iCloud Drive 뿐이고, 나머지는 아래 순서로 직접 정리하세요.

0. 무엇이 용량을 쓰는지 먼저 확인
   Mac   : 시스템 설정 → (내 이름) → iCloud → 저장 공간 '관리…'
   iPhone: 설정 → (내 이름) → iCloud → 저장 공간
   가장 큰 항목부터 손대는 것이 효과가 큽니다.

1. 사진 (보통 가장 큽니다)
   · 동영상이 용량의 대부분입니다. 사진 앱 → 미디어 유형 → 비디오 에서 긴 영상부터 정리하세요.
   · 사진 앱 → 유틸리티 → '중복 항목' 에서 같은 사진을 병합할 수 있습니다.
   · 스크린샷·화면 기록 앨범도 한 번에 지우기 좋습니다.
   · 지운 뒤 '최근 삭제된 항목' 앨범에서 '모두 삭제' 해야 용량이 바로 늘어납니다 (그대로 두면 30일 뒤).
   · 지우기 아까운 원본은 외장 디스크로 내보낸 뒤(파일 → 내보내기 → 수정되지 않은 원본) 지우세요.

2. 기기 백업
   · 저장 공간 관리 → 백업 에서 더 이상 쓰지 않는 예전 iPhone/iPad 백업을 지웁니다.
   · 지금 쓰는 기기는 백업할 앱을 줄이면 다음 백업부터 작아집니다.

3. 메시지
   · 저장 공간 관리 → 메시지 에서 대용량 첨부 파일(사진·동영상)을 크기순으로 보고 지울 수 있습니다.

4. 메일 (iCloud 메일을 쓰는 경우)
   · 첨부 파일이 큰 메일을 지우고, 휴지통과 정크 메일함을 비웁니다.

5. iCloud Drive
   · 이 도구의 scan / clean 명령을 쓰세요.
   · 지운 파일은 iCloud.com → Drive → '최근 삭제된 항목' 에 30일 동안 남습니다.

용량 표시가 바뀌는 데는 몇 분에서 몇 시간이 걸릴 수 있습니다.
"""


def cmd_guide(args: argparse.Namespace, opts: Options) -> int:
    out(bold("iCloud 용량 정리 안내"))
    out(GUIDE.rstrip())
    return 0


# ──────────────────────────────────────────────────────────────────────────
# 명령행
# ──────────────────────────────────────────────────────────────────────────


def _size_arg(text: str) -> int:
    try:
        return parse_size(text)
    except ValueError as err:
        raise argparse.ArgumentTypeError(str(err))


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--root", metavar="폴더", help="iCloud Drive 대신 이 폴더를 대상으로 한다 (시험용)")
    common.add_argument("--out-dir", metavar="폴더", default=DATA_DIR,
                        help="plan·기록·보관 파일을 둘 곳 (기본: ~/iCloud-Cleaner)")

    scanopts = argparse.ArgumentParser(add_help=False)
    scanopts.add_argument("--days", type=int, default=365, metavar="N",
                          help="N일 넘게 쓰지 않은 것을 '오래된 항목'으로 본다 (기본 365)")
    scanopts.add_argument("--min-size", type=_size_arg, default=10**6, metavar="크기",
                          help="이보다 작은 파일은 오래됨·중복 후보에서 뺀다 (기본 1MB)")
    scanopts.add_argument("--free", type=_size_arg, metavar="크기",
                          help="확보하고 싶은 용량. 이만큼 채울 후보만 미리 고른다 (예: 10GB)")
    scanopts.add_argument("--exclude", action="append", default=[], metavar="패턴",
                          help="건드리지 않을 폴더·파일 (예: 'Documents/논문', '*.key'). 여러 번 쓸 수 있다")
    scanopts.add_argument("--include-app-data", action="store_true",
                          help="앱이 관리하는 iCloud 데이터도 후보에 넣는다 (주의해서 사용)")
    scanopts.add_argument("--no-hash", action="store_true", help="중복 파일 비교를 건너뛴다 (빠름)")
    scanopts.add_argument("--no-group", action="store_true",
                          help="통째로 오래된 폴더도 묶지 않고 파일 하나하나를 후보로 낸다")
    scanopts.add_argument("--use-atime", action="store_true",
                          help="'마지막 사용'을 계산할 때 접근 시각도 넣는다 (더 보수적)")
    scanopts.add_argument("--top", type=int, default=15, metavar="N", help="가장 큰 항목을 N개 보여 준다")

    actopts = argparse.ArgumentParser(add_help=False)
    actopts.add_argument("--archive-dir", metavar="폴더", help="--action archive 일 때 복사해 둘 곳 (iCloud 밖)")
    actopts.add_argument("--dry-run", action="store_true", help="무엇을 할지만 보여 주고 실제로는 바꾸지 않는다")
    actopts.add_argument("--include-shared", action="store_true", help="다른 사람과 공유 중인 항목도 처리한다")

    parser = argparse.ArgumentParser(
        prog="icloud_cleaner.py",
        description="iCloud Drive 에서 오래 쓰지 않았거나 필요 없는 파일을 찾아 정리합니다. "
                    "명령을 생략하면 scan(분석만) 을 실행합니다.",
    )
    parser.add_argument("--version", action="version", version="icloud-cleaner " + VERSION)
    sub = parser.add_subparsers(dest="command", metavar="명령")

    p = sub.add_parser("scan", parents=[common, scanopts], help="분석만 한다 (아무것도 지우지 않음)")
    p.add_argument("--plan", metavar="파일", help="후보 목록(plan)을 저장할 CSV 경로")
    p.add_argument("--no-plan", action="store_true", help="plan 파일을 만들지 않는다")
    p.set_defaults(func=cmd_scan)

    p = sub.add_parser("clean", parents=[common, scanopts, actopts], help="분석한 뒤 대화형으로 골라서 정리한다")
    p.add_argument("--action", choices=["trash", "archive", "delete"], help="처리 방법 (생략하면 물어본다)")
    p.set_defaults(func=cmd_clean)

    p = sub.add_parser("apply", parents=[common, actopts], help="plan 파일에서 선택된 줄을 처리한다")
    p.add_argument("plan", metavar="plan.csv")
    p.add_argument("--action", choices=["trash", "archive", "delete"], default="trash",
                   help="처리 방법 (기본: trash = 휴지통으로 이동)")
    p.add_argument("--yes", action="store_true", help="확인 질문 없이 진행한다")
    p.set_defaults(func=cmd_apply)

    p = sub.add_parser("guide", parents=[common], help="사진·백업·메시지 등 직접 정리할 것 안내")
    p.set_defaults(func=cmd_guide)
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    commands = ("scan", "clean", "apply", "guide")
    if not any(a in commands for a in argv) and not any(a in ("-h", "--help", "--version") for a in argv):
        argv = ["scan"] + argv
    args = build_parser().parse_args(argv)
    args.out_dir = os.path.abspath(os.path.expanduser(args.out_dir))
    opts = Options(
        days=max(0, getattr(args, "days", 365)),
        min_size=getattr(args, "min_size", 10**6),
        free=getattr(args, "free", None),
        include_app_data=getattr(args, "include_app_data", False),
        no_hash=getattr(args, "no_hash", False),
        no_group=getattr(args, "no_group", False),
        use_atime=getattr(args, "use_atime", False),
        exclude=list(getattr(args, "exclude", [])),
        root=args.root,
        top=max(1, getattr(args, "top", 15)),
    )
    try:
        return args.func(args, opts)
    except CleanerError as err:
        sys.stderr.write(safe_text("오류: %s\n" % err))
        return 1
    except OSError as err:
        where = " (%s)" % err.filename if err.filename else ""
        sys.stderr.write(safe_text("오류: %s%s\n" % (err.strerror or err, where)))
        return 1
    except KeyboardInterrupt:
        sys.stderr.write("\n중단했습니다.\n")
        return 130


if __name__ == "__main__":
    sys.exit(main())
