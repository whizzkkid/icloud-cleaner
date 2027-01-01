<div align="center">

<h1>🧹 icloud-cleaner</h1>

<p>
<b>iCloud 저장 공간이 가득 찼을 때,</b><br>
<b>iCloud Drive 에서 오래 쓰지 않은 파일을 찾아 안전하게 정리해 주는 Mac 용 도구</b>
</p>

<p>
<img alt="macOS" src="https://img.shields.io/badge/macOS-000000?style=flat-square&logo=apple&logoColor=white">
<img alt="Python 3.9 이상" src="https://img.shields.io/badge/Python-3.9%2B-3776AB?style=flat-square&logo=python&logoColor=white">
<img alt="설치 필요 없음" src="https://img.shields.io/badge/%EC%84%A4%EC%B9%98-%ED%95%84%EC%9A%94%20%EC%97%86%EC%9D%8C-2ea44f?style=flat-square">
<a href="LICENSE"><img alt="MIT 라이선스" src="https://img.shields.io/badge/%EB%9D%BC%EC%9D%B4%EC%84%A0%EC%8A%A4-MIT-yellow?style=flat-square"></a>
<a href="https://github.com/whizzkkid/icloud-cleaner/actions/workflows/test.yml"><img alt="테스트" src="https://github.com/whizzkkid/icloud-cleaner/actions/workflows/test.yml/badge.svg"></a>
</p>

<p>
<a href="#-빠른-시작">빠른 시작</a> •
<a href="#-사용법">사용법</a> •
<a href="#-무엇을-정리-후보로-보나">정리 기준</a> •
<a href="#-안전장치">안전장치</a> •
<a href="#-명령과-옵션">옵션</a> •
<a href="#-자주-묻는-질문">자주 묻는 질문</a>
</p>

<img src="docs/images/overview.png" width="780" alt="scan 명령이 정리 후보를 등급별로 보여 주고, 목표 용량을 채우려면 어디까지 정리해야 하는지 알려 주는 화면">

<p><sub>시험용 데이터로 만든 예시 화면입니다.</sub></p>

</div>

## 💡 이런 때 쓰세요

- "iCloud 저장 공간이 가득 찼습니다" 알림이 뜨는데, 무엇을 지워야 할지 모르겠을 때
- 몇 년 전 자료가 iCloud Drive 어딘가에 쌓여 있는데, 하나하나 찾아보기 막막할 때
- 요금제를 올리기 전에 정리부터 해 보고 싶을 때

## ✨ 특징

- 🔍 **지우기 전에 먼저 보여 줍니다** — 분석(`scan`)은 읽기만 합니다. 지워지는 것은 직접 고르고 확인한 항목뿐입니다.
- ☁️ **내려받지 않고 분석합니다** — 클라우드에만 있는 파일을 분석하려고 내려받지 않습니다. Mac 저장 공간이 줄지 않습니다.
- 🎯 **목표만큼만 골라 줍니다** — `--free 10GB` 처럼 목표를 주면, 안전한 것부터 그만큼 채울 후보만 미리 골라 줍니다.
- 📁 **폴더째로 찾아 줍니다** — 안의 파일이 전부 오래된 폴더는 폴더 하나로 묶어 보여 줍니다. 작은 파일이 수천 개 든 옛날 폴더도 놓치지 않습니다.
- ♻️ **되돌릴 수 있습니다** — 추천 방법은 Finder 휴지통으로 옮기기입니다. 휴지통을 비우기 전에는 원래 자리로 되돌릴 수 있습니다.
- 📦 **설치가 필요 없습니다** — 파일 하나(`icloud_cleaner.py`)입니다. Mac 에 들어 있는 `python3` 만 있으면 됩니다.

> [!NOTE]
> 이 도구가 정리하는 것은 **iCloud Drive(파일)** 입니다.
> iCloud 용량을 함께 쓰는 **사진·기기 백업·메시지·메일**은 스크립트로 안전하게 지울 수 없어서,
> 대신 정리 순서를 안내합니다 → `python3 icloud_cleaner.py guide`

## 🚀 빠른 시작

Mac 의 **터미널** 앱을 열고 아래 세 줄을 실행하세요.

```bash
git clone https://github.com/whizzkkid/icloud-cleaner.git
cd icloud-cleaner
python3 icloud_cleaner.py
```

마지막 줄은 **분석만** 합니다. 아무것도 지우지 않으니 안심하고 실행해도 됩니다.

- **git 이 없다면** — 이 페이지 위쪽의 **Code → Download ZIP** 으로 받아 압축을 풀고, 그 폴더에서 마지막 줄만 실행하세요.
- **처음 실행할 때** — macOS 가 "터미널이 iCloud Drive 의 파일에 접근하려고 합니다" 라고 물으면 허용하세요. 데스크탑·문서 폴더에 대해서도 따로 물을 수 있습니다.
- **개발자 도구를 설치하라고 나오면** — 설치를 누르세요 (Xcode Command Line Tools, 몇 분 걸립니다).

> [!TIP]
> **데스크탑 및 문서 폴더**를 iCloud 에 동기화하고 있다면 그 두 폴더도 iCloud Drive 의 일부로 함께 분석합니다.
> 리포트 맨 위 **살펴본 곳**에 어느 폴더를 보았는지 나오니, 빠진 곳이 없는지 처음에 한 번 확인하세요.

## 📖 사용법

```mermaid
flowchart LR
    A["1단계 · 분석<br/>scan<br/>아무것도 지우지 않음"] --> B["2단계 · 고르기<br/>clean<br/>확인한 것만 처리"]
    B --> C["3단계 · 마무리<br/>휴지통 비우기<br/>이때 용량이 늘어남"]
    C --> D(["iCloud 용량 확보"])
```

### 1단계 · 분석하기

```bash
python3 icloud_cleaner.py scan
```

어디에 용량을 쓰고 있는지(폴더별·종류별·마지막 사용 시점별), 가장 큰 항목, 그리고 **정리 후보**를 보여 줍니다.
확보하고 싶은 양이 있으면 함께 알려 주세요. 그만큼 채울 후보만 미리 골라 줍니다.

```bash
python3 icloud_cleaner.py scan --free 10GB
```

<details>
<summary><b>분석 화면 예시 보기</b></summary>
<br>

<img src="docs/images/scan-usage.png" width="780" alt="scan 리포트 앞부분: 전체 용량, 어디에 쓰고 있는지, 폴더별·종류별·마지막 사용 시점별 막대 그래프">

<img src="docs/images/scan-candidates.png" width="780" alt="scan 리포트 뒷부분: 분류별 정리 후보 목록과 목표 용량 달성 여부">

</details>

### 2단계 · 골라서 정리하기

```bash
python3 icloud_cleaner.py clean
```

안전한 분류부터 차례로 후보를 보여 주고 하나씩 묻습니다.

<div align="center">
<img src="docs/images/clean-pick.png" width="780" alt="clean 명령이 목표 용량을 묻고, 분류마다 후보를 보여 준 뒤 선택을 기다리는 화면">
</div>

| 키 | 뜻 |
|:---:|---|
| `y` | 이 분류를 선택 (목표를 정했다면 목표에 필요한 만큼만) |
| `a` | 목표와 상관없이 이 분류 전부 선택 |
| `p` | 번호로 골라서 선택 (예: `1-5,8`) |
| `l` | 전체 목록 보기 |
| `e` | 폴더 후보를 한 단계 펼쳐서 안쪽을 따로 고르기 |
| `n` / 엔터 | 이 분류는 건너뛰기 |
| `q` | 더 고르지 않고, 지금까지 고른 것으로 다음 단계로 (고른 것이 없으면 그대로 끝남) |

다 고르면 처리 방법을 묻습니다. 마지막에 `yes` 를 입력해야 실행됩니다.

| 처리 방법 | 설명 |
|---|---|
| **휴지통으로 이동** (추천) | Finder 휴지통으로 옮깁니다. 휴지통에서 '되돌려 놓기'가 됩니다. **휴지통을 비워야 용량이 늘어납니다.** |
| 다른 곳에 보관 | 외장 디스크 등 iCloud 밖의 폴더에 복사하고, 복사본이 원본과 같은지 확인한 뒤 iCloud 에서 지웁니다. 클라우드에만 있는 파일은 복사하는 동안 내려받습니다. |
| 바로 삭제 | 휴지통을 거치지 않습니다. `delete` 를 입력해야 실행됩니다. |

> [!TIP]
> 처음에는 `--dry-run` 을 붙여 보세요. 실제로는 아무것도 바꾸지 않고, 무엇이 처리될지만 보여 줍니다.
>
> ```bash
> python3 icloud_cleaner.py clean --dry-run
> ```

### 3단계 · 마무리하기

<div align="center">
<img src="docs/images/clean-done.png" width="780" alt="고른 항목의 요약을 보여 주고, 처리 방법을 고른 뒤 yes 를 입력하자 완료 안내가 나오는 화면">
</div>

- 휴지통으로 옮겼다면 Finder 에서 확인한 뒤 **휴지통을 비우세요.** 비워야 iCloud 용량이 늘어납니다.
- 지운 파일은 보통 30일 동안 [iCloud.com](https://www.icloud.com) → Drive → **최근 삭제된 항목**에서 복구할 수 있습니다.
  용량이 바로 늘지 않으면 그곳에서 완전히 삭제하세요.
- 사진·백업 등 나머지는 `python3 icloud_cleaner.py guide` 의 안내를 따라 직접 정리하세요.

## 📂 무엇을 정리 후보로 보나

안전한 것부터 차례로 보여 줍니다. 목표 용량을 주면 이 순서대로 채웁니다.

| 등급 | 분류 | 기준 |
|:---:|---|---|
| 🟢 안전 | 휴지통에 이미 있는 항목 | iCloud Drive 휴지통에 남아 용량을 차지하는 것 |
| 🟢 안전 | 임시 파일·받다 만 파일 | `.crdownload`, `.part`, `~$문서.docx`, `__MACOSX` 등<br>(하루 이상 지난 것만) |
| 🟡 대체로 안전 | 개발 캐시·의존성 폴더 | `node_modules`, `.venv`, `__pycache__`, `DerivedData` 등<br>다시 만들 수 있는 폴더 |
| 🟡 대체로 안전 | 설치 파일 | `.pkg`, `.exe` 등 30일 넘게 쓰지 않은 것<br>`.dmg`·`.iso` 는 Downloads 폴더에 있거나<br>인터넷에서 내려받은 표시가 있는 것만 |
| 🟡 대체로 안전 | 내용이 똑같은 중복 파일 | 내용을 실제로 비교해 완전히 같은 것만<br>(하나는 남깁니다) |
| 🟠 검토 필요 | 오래된 스크린샷·화면 기록 | `스크린샷 …`, `화면 기록 …`, `Screenshot …` 중 90일 넘은 것 |
| 🟠 검토 필요 | 오랫동안 사용하지 않은 항목 | 365일(`--days`) 넘게 쓰지 않은<br>1MB(`--min-size`) 이상 파일·폴더 |

- **'마지막 사용'** 은 수정한 날, 만든 날, Finder 의 '최근 사용일'(열어 본 날) 중 가장 최근 날짜입니다.
- 목표를 주지 않으면 plan 파일에는 🟢·🟡 등급만 미리 선택해 둡니다. 🟠 등급은 직접 보고 고르세요.

<details>
<summary><b>폴더 단위로 묶는 규칙</b></summary>
<br>

- 안의 모든 것이 오래된 폴더는 파일 하나하나 대신 **폴더 하나**로 보여 줍니다.
  `--no-group` 으로 끌 수 있고, `clean` 에서 `e` 로 펼칠 수 있습니다.
- 코드·논문 같은 **프로젝트 폴더**(`.git`, `package.json`, `.tex` + `.bib` 등이 있는 폴더)는 통째로만 다룹니다.
  요즘도 쓰는 프로젝트 안의 오래된 그림 파일을 낱개로 지워서 프로젝트가 깨지는 일을 막기 위해서입니다.
- `.app`, `.pages`, `.photoslibrary` 처럼 Finder 가 파일 하나로 보여 주는 패키지도 통째로만 다룹니다.
- 직접 만든 디스크 이미지(암호를 건 보관함 등)일 수 있는 `.dmg`·`.iso` 는 설치 파일로 보지 않습니다.

</details>

## 🔒 안전장치

지우는 도구이므로, 헷갈리면 **지우지 않는 쪽**을 택하도록 만들었습니다.

- **읽기만 하는 분석** — `scan` 은 아무것도 바꾸지 않습니다. 클라우드에만 있는 파일은 내용을 열지 않습니다 (중복 비교도 이미 내려받아 둔 파일끼리만 합니다).
- **처리 직전에 다시 확인** — 항목마다 하나하나 다시 봅니다. 분석한 뒤에 크기나 수정 시각이 바뀐 것은 건너뜁니다.
- **지킬 곳은 지킵니다** — iCloud 폴더 밖의 경로, 심볼릭 링크, `Desktop`·`Documents`·`Downloads` 같은 기본 폴더 자체는 지우지 않습니다.
- **공유 항목 보호** — 다른 사람과 공유 중인 항목은 표시만 하고 자동으로 고르지 않으며, `--include-shared` 없이는 처리하지 않습니다. (지우면 상대방에게서도 사라질 수 있습니다.)
- **중복 파일은 원본 확인 후에** — 지우기 직전에 남길 원본이 그대로 있는지 다시 확인합니다. 원본이 없어졌거나 바뀌었으면 지우지 않습니다.
- **기록을 남깁니다** — 처리한 내용은 `~/iCloud-Cleaner/logs/` 에 적어 둡니다.

<details>
<summary><b>더 자세한 규칙</b></summary>
<br>

- 폴더를 통째로 후보에 올리는 것은 안을 **전부 확인한 경우뿐**입니다. 읽지 못한 하위 폴더가 있거나,
  iCloud 에 올라가지 않아 이 Mac 에만 있는 내용(`.nosync`, `tmp`, `*.tmp`)이 들어 있는 폴더는 통째 후보에서 뺍니다.
  처리 직전에도 같은 확인을 다시 합니다. (다시 만들 수 있는 개발 캐시 폴더는 예외입니다.)
- `--exclude` 에 걸리는 것이 안에 들어 있는 프로젝트·패키지·폴더는 통째로도 후보에 올리지 않습니다.
- 중복 파일의 '남길 원본'은 같은 실행에서 다른 이유로도 후보에 올리지 않습니다.
- '보관'은 복사본의 파일 수와 크기가 원본과 같을 때만 원본을 지웁니다. 실패하거나 중간에 멈추면 원본은 그대로입니다.
  Mac 에서는 `ditto` 로 복사해 Finder 태그·메모 같은 속성도 함께 옮깁니다.
- 내려받지 않은 구형 자리표시 파일(`.이름.icloud`)이 든 폴더는 보관하지 않고 건너뜁니다.
- plan 파일의 크기·수정 시각 값을 읽을 수 없는 줄은 처리하지 않습니다 (바뀌었는지 확인할 수 없으므로).

</details>

## 🔧 명령과 옵션

| 명령 | 하는 일 |
|---|---|
| `python3 icloud_cleaner.py scan` | 분석만 합니다. 명령을 생략해도 `scan` 입니다 |
| `python3 icloud_cleaner.py clean` | 분석한 뒤 대화형으로 골라서 정리합니다 |
| `python3 icloud_cleaner.py apply <plan>` | plan 파일에서 선택된 줄을 처리합니다 |
| `python3 icloud_cleaner.py guide` | 사진·백업·메시지 정리 방법을 안내합니다 |

<details>
<summary><b>옵션 전체 보기</b></summary>
<br>

**무엇을 후보로 볼지**

| 옵션 | 기본값 | 설명 |
|---|---|---|
| `--days N` | 365 | N일 넘게 쓰지 않은 것을 오래된 항목으로 봅니다 |
| `--min-size 크기` | 1MB | 이보다 작은 것은 오래됨·중복 후보에서 뺍니다 |
| `--free 크기` | 없음 | 확보할 목표. 예: `10GB` |
| `--exclude 패턴` | 없음 | 건드리지 않을 폴더·파일. 여러 번 쓸 수 있습니다.<br>예: `--exclude 'Documents/논문' --exclude '*.key'` |
| `--no-group` | 꺼짐 | 오래된 폴더를 묶지 않고 파일 단위로 냅니다 |
| `--no-hash` | 꺼짐 | 중복 비교를 건너뜁니다 (빠름) |
| `--include-app-data` | 꺼짐 | 앱이 iCloud 에 저장한 데이터도 후보에 넣습니다.<br>앱 데이터가 깨질 수 있으니 주의하세요 |
| `--use-atime` | 꺼짐 | '마지막 사용'에 접근 시각도 넣습니다 (더 보수적) |

**어떻게 처리할지**

| 옵션 | 기본값 | 설명 |
|---|---|---|
| `--action trash\|archive\|delete` | `clean`: 물어봄, `apply`: trash | 처리 방법 |
| `--archive-dir 폴더` | `~/iCloud-Cleaner/archive` | 보관할 곳 (iCloud 밖이어야 함) |
| `--dry-run` | 꺼짐 | 실제로 바꾸지 않고 보여 주기만 |
| `--include-shared` | 꺼짐 | 다른 사람과 공유 중인 항목도 처리합니다 |
| `--yes` | 꺼짐 | (`apply` 전용) 확인 질문 없이 진행합니다 |

**그 밖**

| 옵션 | 기본값 | 설명 |
|---|---|---|
| `--top N` | 15 | 리포트에 보여 줄 '가장 큰 항목' 수 |
| `--plan 파일` / `--no-plan` | 자동 저장 | (`scan` 전용) plan 파일 위치를 정하거나 만들지 않습니다 |
| `--out-dir 폴더` | `~/iCloud-Cleaner` | plan·기록 파일을 둘 곳 |
| `--root 폴더` | iCloud Drive | 다른 폴더를 대상으로 시험해 볼 때 |

</details>

## 📝 plan 파일로 꼼꼼히 고르기

후보가 많으면 표로 보는 편이 편합니다. `scan` 은 후보 전체를 CSV 로 저장합니다
(`~/iCloud-Cleaner/plan-날짜-시각.csv`). Numbers 나 Excel 로 열어 `선택` 칸을 고치세요.
**`선택` 칸에 `x` 가 있는 줄만** 처리됩니다.

먼저 무엇이 처리될지 확인하고,

```bash
python3 icloud_cleaner.py apply ~/iCloud-Cleaner/plan-20270101-120000.csv --dry-run
```

괜찮으면 실제로 처리합니다 (기본: 휴지통으로 이동).

```bash
python3 icloud_cleaner.py apply ~/iCloud-Cleaner/plan-20270101-120000.csv
```

> [!IMPORTANT]
> - 고칠 칸은 `선택` 하나입니다. `경로`, `bytes`, `mtime`, `폴더`, `원본…` 칸은 처리 직전의 확인에 쓰이므로 그대로 두세요. 값이 달라진 줄은 지우지 않고 건너뜁니다.
> - Numbers 에서는 **파일 → 다음으로 내보내기 → CSV**, Excel 에서는 **CSV UTF-8** 형식으로 저장하세요.
> - plan 을 만든 뒤 시간이 지났다면 `scan` 을 다시 하는 편이 좋습니다.

## ❓ 자주 묻는 질문

<details>
<summary><b>용량이 줄지 않아요.</b></summary>
<br>

휴지통으로 옮긴 것은 휴지통을 비워야 합니다. 비운 뒤에도 그대로라면 iCloud.com 의 '최근 삭제된 항목'을 비우고 조금 기다려 보세요. 표시가 바뀌는 데 시간이 걸립니다.

</details>

<details>
<summary><b>사진이 용량을 가장 많이 차지하는데, 사진도 정리해 주나요?</b></summary>
<br>

아니요. 사진 보관함·기기 백업·메시지·메일은 스크립트로 건드리면 위험해서 다루지 않습니다.
대신 `python3 icloud_cleaner.py guide` 가 어디서부터 어떻게 정리하면 되는지 순서대로 안내합니다.

</details>

<details>
<summary><b>휴지통으로 옮기기가 실패합니다 (오류 -1743).</b></summary>
<br>

시스템 설정 → 개인정보 보호 및 보안 → 자동화 에서 터미널이 Finder 를 제어하도록 허용하세요.

</details>

<details>
<summary><b>휴지통으로 옮길 때 Finder 가 확인 창을 띄웁니다.</b></summary>
<br>

창에서 계속을 누르면 진행됩니다 (40개 묶음마다 한 번 요청합니다). 매번 뜨는 것이 번거로우면
Finder → 설정 → 고급 에서 iCloud Drive 에서 제거하기 전 경고를 끌 수 있습니다.

</details>

<details>
<summary><b>후보가 너무 적어요 / 많아요.</b></summary>
<br>

`--days 180` 처럼 기간을 줄이면 늘어나고, `--exclude` 로 지킬 폴더를 빼면 줄어듭니다.

</details>

<details>
<summary><b>iCloud Drive 대신 다른 폴더로 시험해 보고 싶어요.</b></summary>
<br>

`--root <폴더>` 를 붙이면 그 폴더를 대상으로 동작합니다.

</details>

## 🔬 검증된 것과 아닌 것

> [!IMPORTANT]
> 실제 iCloud 계정에서의 동작은 아직 확인하지 못했습니다.
> 처음에는 `--dry-run` 으로 확인하고, 작은 분류 하나부터 휴지통으로 옮겨 보는 것을 권합니다.

- **자동 테스트로 확인한 것** — 가짜 iCloud 폴더에서의 분석·분류·plan·삭제·보관·보호 규칙 (Linux, macOS).
  실제 macOS 에서는 파일 플래그와 생성일 읽기, Finder '최근 사용일'과 '내려받은 파일' 표시 읽기,
  Finder 를 통한 휴지통 이동(한글·공백·따옴표가 든 이름 포함), `ditto` 보관 복사(속성·링크 유지),
  속성 조회 방식(공유 여부 확인에 쓰는 것과 같은 방식), 그리고 macOS 기본 Python 3.9 에서의 동작.
- **실제 iCloud 계정에서는 확인하지 못한 것** — 테스트 환경에는 iCloud 계정이 없습니다.
  클라우드에만 있는 파일의 표시, 공유 중인 항목의 판별, iCloud Drive 파일을 휴지통으로 옮길 때의 Finder 동작,
  `brctl quota` 로 읽는 남은 용량, 데스크탑·문서 폴더가 실제로 어떤 모양으로 놓여 있는지는 실제 Mac 에서 처음 확인하게 됩니다.
  공유 폴더가 있다면 `--exclude` 로 미리 빼 두는 편이 안전합니다.
- **이 문서의 예시 화면** — 시험용 데이터로 도구를 실행해 받은 출력입니다. Mac 이 아닌 환경에서 만들었기 때문에
  '클라우드' 표시와 휴지통으로 옮기는 동작은 흉내 내어 넣었습니다.

## 🧪 테스트

```bash
python3 -m unittest discover -s tests -v
```

가짜 iCloud 폴더를 만들어 분석·분류·실행을 검사합니다. 표준 라이브러리만 씁니다.

## 📄 라이선스

MIT 라이선스입니다. 자세한 내용은 [LICENSE](LICENSE) 파일을 보세요.
