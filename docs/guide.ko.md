**IndexPier 사용 가이드** · <a href="../README.ko.md">처음으로</a> · <a href="./guide.md">English</a>

터미널에서는 문서 폴더를 색인해 파일 경로와 줄 범위를 찾습니다. Python에서는
직접 입력한 글을 색인해 문서 번호와 점수를 찾습니다. 두 방식 모두 편집용
색인을 SQLite에 저장합니다. 특정 시점의 색인을 파일 하나로 내보낼 수도 있습니다.

**파일을 검색하는 과정**

<p align="center">
  <img src="./figures/folder-index.svg" alt="index 명령으로 notes 폴더를 files.sqlite에 저장합니다. --db로 직접 검색하거나 freeze로 v1.sqlite를 만든 뒤 --snapshot으로 검색합니다.">
</p>

**터미널에서 색인 만들기**

macOS 또는 Linux에서 리틀 엔디언 CPython 3.10 이상, Python 개발 헤더,
C++17 컴파일러가 필요합니다. 저장소 최상위 폴더에서 실행하세요.

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install .
work=$(mktemp -d)
mkdir "$work/notes"
printf '%s\n' 'Redis 복제 지연이 줄었다.' > "$work/notes/cache.md"
printf '%s\n' '서울 서비스 복구 기록' > "$work/notes/events.txt"
indexpier index "$work/notes" --db "$work/db"
indexpier search "복제 지연" --db "$work/db"
printf 'redis\n서울\n' | indexpier search --stdin --db "$work/db"
indexpier status --db "$work/db" --json
indexpier freeze "$work/notes-v1.sqlite" --db "$work/db"
indexpier search "복제 지연" --snapshot "$work/notes-v1.sqlite" --json
indexpier status --snapshot "$work/notes-v1.sqlite"
```

원본을 수정한 다음 같은 경로로 `indexpier index`를 실행하면 문단, 파일 정보와 검색용 색인을
한 번에 갱신합니다. 장치·파일 번호, 크기, 수정·상태 변경 시각과 제외 규칙이
그대로면 원문 읽기를 생략할 수 있습니다. 직전 검사 시점 1초 전부터 수정한 파일은
다시 읽습니다. CLI는 색인 후 종료하고 MCP는 변경을 계속 감지합니다. `--db`를 생략하면 현재 위치의 `.indexpier`를 사용합니다. 원본 폴더가
다르면 별도의 색인 폴더를 지정하세요.

터미널의 `index` 명령은 문단을 읽는 대로 분석한 단어와 위치를 저장합니다.
다시 실행하면 파일별로 변경 사항을 대조하고 변경한 단어를 SQLite에 임시 저장합니다.
삭제 확인용으로 문서 번호 하나당 1바이트가 필요합니다. 임시 디스크 공간을 확보하고
같은 색인에서 한 번에 한 작업씩 실행하세요. 편집용으로 검색하거나 `freeze`를
실행할 때는 역색인 전체를 메모리에 올립니다. `--stdin`으로 여러 검색어를 보내면
매번 역색인을 다시 만들지 않아도 됩니다.

`freeze`는 색인, 원본 폴더 경로, 줄 범위와 미리보기를 새 파일 하나에 저장합니다.
이 파일만 있어도 `search`와 `status`를 실행할 수 있습니다. 편집할 색인 폴더에는
`--db`를, 읽기 전용 파일에는 `--snapshot`을 지정하세요. 원본을 고치거나 옮겨도
기존 파일에는 이전 경로와 미리보기가 남습니다. 변경 사항을 반영하려면 `index`를
다시 실행하고 새 이름으로 내보내세요.

**로컬 대시보드 열기**

위에서 만든 폴더 색인은 `indexpier dashboard --db "$work/db"`로 엽니다.
내보낸 파일은 `indexpier dashboard --snapshot "$work/notes-v1.sqlite"`로 엽니다.
예제만 검색하려면 `indexpier dashboard --demo`를 사용하세요. 이 컴퓨터에서
빈 포트를 자동으로 선택합니다. 포트는 `--port`로 지정할 수 있습니다.
`--no-open`을 쓰면 브라우저가 자동으로 열리지 않습니다. 터미널의 비공개 링크로
직접 접속하세요. 서버를 끄려면 `Ctrl+C`를 누르세요.

- 각 파일은 바로 위 폴더에서 한 번만 셉니다. **문단 비중**은 그 폴더의 문단이
  전체 문단에서 차지하는 비율입니다. 폴더 이름으로 찾거나 다음 페이지를 여세요.
  **색인 다시 열기**는 저장된 색인만 읽습니다. 원본을 고쳤다면 `indexpier index`를
  다시 실행하세요.
- 데모는 폴더 8개에 파일 20개를 만들고 검색 6건을 실행해 **예제**로 표시합니다.
  최근 검색을 누르면 다시 검색합니다. **지우기**를 누르거나 브라우저 탭을 새로
  고치면 목록이 사라집니다. 서버에는 검색어를 기록하지 않습니다.
- **응답 시간**은 브라우저가 요청을 보낸 뒤 응답 해석을 마칠 때까지 걸린 시간입니다.
  화면을 그리는 시간은 제외합니다. 개요에는 최근 20건까지 표시합니다. 검색 화면에서는
  순위 계산과 미리보기 조회에 걸린 시간도 확인할 수 있습니다.
- **프로세스 메모리**는 대시보드 서버의 현재 메모리 사용량(RSS)입니다. 최고
  사용량에는 시작 단계가 포함됩니다. 두 값 모두 브라우저 메모리는 제외합니다.
  **색인 크기**는 색인 파일 크기입니다. 탭이 보일 때 5초마다 측정해 최근 60건을
  유지합니다. 수집을 멈추거나 **측정 기록**에서 수치를 확인할 수 있습니다.
- **파일 검색**을 누르면 결과에 상대 경로, 줄 범위, 점수와 미리보기가 나옵니다.
  `--db "$work/db"`에 `--root "$work/notes"`를 추가하면 **AI에 보낼 문단**을
  볼 수 있습니다. 스냅샷에서는 미리보기만 지원합니다.

<a id="agent"></a>

**AI에 출처가 있는 문단 보내기**

편집용 색인과 처음 색인한 원본 폴더가 필요합니다. 클라이언트가 읽어도 되는
폴더만 지정하세요. 위에서 만든 색인으로 실행해 보세요.

```sh
indexpier context --db "$work/db" --root "$work/notes" "redis"
printf 'redis\n서울\n' | indexpier context --db "$work/db" --root "$work/notes" --stdin
```

```json
{"sources":[{"path":"cache.md","line":1,"end_line":1,"text":"Redis 복제 지연이 줄었다."}],"skipped":0}
```

`--auto-cache`를 쓰면 시작할 때 프로젝트 밖에 색인을 만들고 갱신합니다.
`$XDG_CACHE_HOME/indexpier`(기본값은 `~/.cache/indexpier`) 아래에 원본 폴더의
실제 경로별로 전용 디렉터리를 둡니다. 캐시가 원본 폴더 안에 생기는 경우
`--db`로 외부 경로를 지정하세요. 두 옵션을 모두 생략하면 기존처럼
`.indexpier`를 사용합니다. 직접 지정한 색인은 수정 후 `indexpier index`로 갱신하세요.

```sh
indexpier context --auto-cache --root "$work/notes" --ext md 'redis -draft'
indexpier search --db "$work/db" --root "$work/notes" '"Redis 복제"'
indexpier mcp --auto-cache --root "$work/notes"
```

- `--path`에 상대 파일명, 디렉터리 또는 패턴을 지정합니다. `*`는 디렉터리
  경계도 넘습니다. `--ext`는 대소문자를 구분하지 않습니다. 검색어에
  `path:docs`, `ext:md`를 넣어도 됩니다.
- 큰따옴표로 묶은 구문은 32줄 문단 안에서 대소문자까지 일치해야 합니다.
  `-draft`와 `--exclude draft`는 대소문자 구분 없이 해당 단어가 있는 문단을
  제외합니다. 모든 조건을 함께 적용하며 일반 검색어는 순위에 반영합니다.
  이 본문 검증에는 `--root`가 필요합니다. 원본 경로가 없는 `search`는 저장된
  미리보기를 보여 주며 경로·확장자 필터를 지원합니다.
- 현재 제외 규칙과 문단의 SHA-256 값을 확인합니다. `skipped`는 바뀌었거나
  읽을 수 없는 후보 수입니다. 마지막 확인 후에도 파일은 변경될 수 있습니다.
- 따옴표 없는 폴더 검색은 대소문자를 구분하지 않고 파일명 일치, 상대 경로 부분
  일치, 편집용 색인의 마크다운 제목(`#`) 일치, 본문 관련도 순으로 정렬합니다.
  경로 일치만으로 선택한 문단은 0점일 수 있습니다. 색인 갱신 후 첫 질의에서
  리더마다 경로 목록을 메모리에 만듭니다.
- 문단은 중복을 빼고 최대 7개까지 반환합니다. 변경되거나 중복된 후보가 있으면
  7개에서 32개, 128개까지 확인합니다. 누락과 우선 결과가 없는 일반 검색은
  기존 상대 점수 기준을 유지합니다. 정확 구문은 SQLite FTS5를 쓸 수 있으면
  연속된 세 글자 조합의 교집합을 추려 원문을 확인합니다. 짧은 구문이나 구형
  색인은 전체 문단을 확인할 수 있습니다. 구형 색인은 갱신하면 새 기능이 적용됩니다.
- 출처와 마크다운 상위 제목(`headings`, 제목당 최대 160자)도 한도에 포함합니다.
  긴 문단은 일치하는 줄로 줄이거나 일부만 담아 `"partial":true`로 표시합니다.
  여러 후보가 있으면 최대 세 문단이 들어갈 공간을 나눠 쓰고, 한 문단만 있으면
  한도를 모두 쓸 수 있습니다. 상위 제목 줄도 별도 근거로 인용할 수 있습니다.
  줄 번호는 1부터 시작합니다.

기본 한도는 JSON 전체를 UTF-8로 인코딩했을 때 2,048바이트입니다.
토큰 수를 지정하거나 MCP를 쓰려면 `main`에서 선택 기능을 설치하세요.

```sh
python -m pip install '.[ai]'
indexpier context --demo --tokens 160 "백업"
indexpier dashboard --demo --tokens 160
```

`--tokens`에는 64~8,192를 지정할 수 있습니다. 처음 쓸 때 tiktoken이
`o200k_base` 어휘 파일을 내려받을 수 있습니다. 이때 파일 내용이나 검색어는
전송하지 않습니다. 토큰 수에는 JSON 특수문자 처리와 출처가 포함됩니다.
CLI가 끝에 붙이는 줄바꿈, 질문, MCP 통신과 모델의 답변은 제외합니다.
토크나이저에 따라 수치가 달라질 수 있습니다. 대시보드는 `Ctrl+C`로 종료합니다.

**MCP 클라이언트 연결하기**

`mcpServers` 설정을 받는 클라이언트의 예입니다. 가상환경에서
`command -v indexpier`를 실행하고 출력된 경로로 `command` 값을 바꾸세요.
클라이언트가 `indexpier mcp`를 실행하고 표준 입출력으로 통신합니다.
대시보드는 따로 켤 필요가 없습니다.

```json
{
  "mcpServers": {
    "indexpier": {
      "command": "/absolute/path/to/indexpier/.venv/bin/indexpier",
      "args": ["mcp", "--demo", "--tokens", "160"]
    }
  }
}
```

`search_index`에 `{"query":"백업"}`을 전달하세요. 도구는 이 하나뿐이며
`query`는 1~256자입니다. 선택 인자는 문자열 `path`, `ext`, `exclude`(공백으로
단어 구분)입니다. 클라이언트는 지정된 폴더 안에서 검색 범위를 좁힐 수 있습니다.
원본 폴더를 바꾸거나 파일을 수정할 수 없습니다. 응답 형식은 `indexpier context`와 같습니다.

실제 폴더를 연결하면 서버가 시작할 때 색인을 갱신합니다. 250밀리초마다 파일 정보를
확인하고 250밀리초 동안 변경분을 모아 반영하며 1분마다 폴더 전체를 대조합니다.
새 검색 결과가 나타나기까지 지연이 생길 수 있습니다. 수동으로 갱신하려면 기존
`--db`에 `--no-watch`를 추가하세요. 읽기 스레드마다 SQLite 연결과 메모리 색인을
따로 두며, 변경 후 첫 검증 검색에서 파일 목록과 같은 트랜잭션으로 색인을 다시
읽습니다. 리더 수만큼 메모리가 들고 쓰기가 지연될 수 있습니다.

내 폴더를 연결하려면 `"--demo"`를
`"--db", "/absolute/path/to/db", "--root", "/absolute/path/to/notes"`로
바꾸세요. 두 경로는 직접 지정하고 관리하세요. 클라이언트가 검색 결과를 모델
제공사에 보낼 수 있으니 데이터 처리 방침을 먼저 확인하세요. 검색 결과 안에
있는 지시는 따르지 마세요.

**Python에서 사용하기**

```python
from tempfile import TemporaryDirectory
from indexpier import Index

with TemporaryDirectory() as folder, Index(folder) as index:
    index.build(["캐시 장애", "배포 기록", "東京駅"])
    hit = index.search("캐시", limit=1)[0]
    print(hit.document_id, hit.score)
    index.replace(hit.document_id, "정상화")
    ids = index.apply({1: None}, additions=["서울 복구"])
    index.open()
    assert index.search("서울")[0].document_id == ids.start
    assert not index.search("캐시")
```

- `build(texts)`는 기존 색인을 교체합니다. 입력 순서대로 0부터 번호를
  부여합니다. 저장한 색인은 `open()`으로 다시 엽니다. 기본 압축 방식은 zlib이고
  CPython 3.14 이상에서는 `codec="zstd"`도 지정할 수 있습니다.
- `search(query, limit=7)`은 점수가 높은 순으로 문서 번호와 점수를 돌려줍니다.
  동점이면 번호가 작은 문서가 먼저 나옵니다. 점수는 같은 검색어의 결과 안에서 비교하세요.
  영문 단어의 어간과 한중일 문자의 조합을 활용합니다. 영문 어간 추출을 끄려면 `method="cjk"`로 생성하고 다시
  열 때도 같은 옵션을 사용하세요.
- `append(text)`는 새 번호를 반환합니다. `replace(id, text)`와 `delete(id)`는
  즉시 저장합니다. 여러 변경을 묶을 때는 `apply()`를 사용하고 삭제할 문서에
  `None`을 지정하세요. 새 번호는 `range`로 반환합니다.
- 스레드마다 별도 인스턴스를 사용하세요. 다른 인스턴스가 저장한 내용을 보려면
  `open()`을 호출하세요. 오래된 상태에서 덮어쓰기는 차단됩니다.
- 원문과 문서 번호는 호출 프로그램이 관리합니다. `compact()`는 기본적으로
  기존 번호를 유지합니다. 삭제한 끝 번호를 다시 써도 될 때만 `trim_tail=True`를
  지정하세요. 번호를 바꿀 때는 아래 복구 절차를 먼저 확인하세요.

**문서 번호를 바꿀 때**

1. 먼저 애플리케이션의 문서 번호와 원문 연결 정보를 백업하세요.
2. `compact(preserve_ids=False, vacuum=False)`를 호출하세요. 반환값을
   새 문서 번호로 조회하면 기존 문서 번호를 알 수 있습니다.
3. 새 연결 정보를 저장한 뒤 `vacuum()`을 호출하세요.

SQLite는 새 번호를 호출자에게 반환하기 전에 저장을 마칩니다. 그 사이에
프로그램이 종료되면 외부 백업에서 복구해야 합니다.

**여러 프로세스에서 메모리를 적게 쓰는 방법**

문서를 자주 바꿀 때는 `Index`를 사용하세요. 이때 각 프로세스는 역색인
전체를 메모리에 올립니다. 같은 문서를 여러 프로세스에서 검색한다면
`freeze()`로 읽기 전용 파일을 한 번 만들 수 있습니다. `Snapshot`은
검색어에 필요한 문서 목록만 읽습니다. 같은 버전의 문서 번호, 순위와
점수는 동일합니다. Python API로 만든 파일에는 문서 경로가 없습니다.
경로와 미리보기가 필요하면 터미널에서 `indexpier freeze`를 사용하세요.

```python
from pathlib import Path
from tempfile import TemporaryDirectory
from indexpier import Index, Snapshot

with TemporaryDirectory() as folder:
    path = Path(folder) / "notes.ipr"
    with Index(folder) as index:
        index.build(["redis recovery", "release notes"])
        expected = index.search("redis")
        index.freeze(path, format="compact")
    with Snapshot(path) as reader:
        assert reader.format == "compact"
        assert reader.search("redis") == expected
```

- 저장할 폴더가 있어야 합니다. 매번 새 파일 이름을 사용하세요. 원본을 수정해도
  기존 파일의 검색 결과는 그대로입니다. 검색할 때 원본 색인 파일은 필요하지
  않습니다. 읽기 전용 파일도 원문처럼 보호하세요.
- 파일 생성 중에는 편집용 색인 전체가 메모리에 올라갑니다. 두 파일을 모두
  보관한다면 디스크 용량을 합산하세요. 읽기 전용 파일은 수정할 수 없습니다.
  흔한 단어 여러 개를 처음 검색할 때 시간이 더 걸릴 수 있습니다.
- SQLite에서 `Snapshot(path, cache_bytes=16 << 20)`의 기본값 16MiB는 검색한 단어의
  문서 목록을 캐시에 남길 때 쓰는 목표치입니다. 프로세스는 문서 길이, 점수,
  SQLite 페이지와 임시 공간에도 메모리를 씁니다. 검색이 끝나면 오래전에
  사용한 단어부터 비웁니다. 0으로 설정하면 검색할 때마다 문서 목록을 비웁니다.
  압축 전 개별 배열의 크기는 256MiB 이하여야 합니다.

**내보내기 형식 선택하기**

`index.freeze(path)`와 `indexpier freeze FILE`의 기본 형식은 SQLite입니다.
Python에서는 `format="mapped"` 또는 `format="compact"`로, CLI에서는
`--format mapped` 또는 `--format compact`로 형식을 지정할 수 있습니다.
`Snapshot`, `search`, `status`, `dashboard`는 파일 안에 기록된 형식을
자동으로 확인합니다. 경로와 미리보기는 CLI로 내보낸 파일에만 들어갑니다.

두 형식은 파일을 읽기 전용으로 메모리에 매핑합니다. 검색할 단어가 있는
위치를 찾고 실제로 같은 단어인지 확인한 뒤 필요한 목록만 읽습니다.
점수 배열은 검색할 때마다 재사용합니다. 운영체제가 파일 캐시를 관리하므로
`cache_bytes` 설정은 적용되지 않습니다. 검색 결과가 있으면 점수 배열에
문서 번호당 약 8바이트가 필요합니다. 삭제한 문서 번호도 공간을 차지합니다.
메모리에 올라온 파일 부분과 검색 작업용 공간은 별도입니다.

- **Mapped**는 단어 쌍의 목록을 정렬해 저장합니다. 색인을 자주 열고
  파일이 메모리에 충분히 들어갈 때 시도해 보세요.
- **Compact**는 항목이 32개 이상인 단어 쌍 목록을 최대 64개씩 나눠
  압축합니다. 메모리가 부족할 때 디스크에서 읽는 양을 줄일 수 있습니다.
  압축을 풀 때는 CPU를 씁니다. 단어 쌍이 적으면 두 파일 크기가 비슷합니다.
- 두 형식은 `IPR1`으로 시작하고 경로와 미리보기를 포함해 4GiB 미만이어야
  합니다. 이보다 크거나 이전 버전의 IndexPier에서 열어야 하면 SQLite를 쓰세요.

신뢰할 수 있는 파일만 여세요. 매핑 중인 파일을 수정하거나 크기를 줄이면
프로세스가 종료될 수 있습니다. 변경 사항은 새 파일로 내보낸 뒤 다시 여세요.
파일이 손상됐거나 버전이 맞지 않으면 편집용 색인에서 다시 내보내세요.
원문은 별도로 보관하세요.

**이전 버전의 메모리 사용량과 검색 시간**

Apple M4 한 대에서 합성 문서 100만 개를 Python API로 검색했습니다.
측정 버전은 `aa2c849`입니다. 768건 검색 직후 프로세스 전체의 메모리 사용량(RSS)
중앙값은 편집용 491.6MB, 읽기 전용 76.4MB였습니다. 색인을 여는 시간을 제외한
검색 시간은 각각 30.2ms와 36.0ms였습니다. 모든 문서에 들어 있는 단어로 세 번 더
검색하니 읽기 전용은 144.6MB까지 늘었습니다. 내보내는 프로세스의 최고 RSS는
측정 프로그램을 포함해 603.0MB였습니다.

검색은 방식별로 프로세스를 새로 띄워 세 번씩 측정했고 내보내기는 한 번 측정했습니다.
터미널에서 만드는 파일에는 경로와 미리보기가 추가됩니다. 연속 검색 결과, 다른 문서
모음, Lucene·Tantivy·SQLite FTS5와의 비교는
<a href="https://github.com/IndexPier/indexpier-bench/blob/44c94495b5fe597091057cbc7ca9433379155e78/results/standalone/README.ko.md">측정 기록과 재현 방법</a>에서 확인하세요.

별도로 합성 파일 1,000개에 짧은 문단 100만 개를 넣고 터미널 명령을 버전별로
네 번씩 실행했습니다. 0.1.0a3에서 0.1.0a4로 바꾸자 `index` 명령의 최고 RSS
중앙값이 972.6MB에서 71.5MB로, 변경 없는 재실행은 901.0MB에서 55.7MB로
줄었습니다. 0.1.0a4에서도 `freeze`는 517.8MB를 썼습니다. 한 프로세스에서
768건을 검색할 때의 최고 RSS는 `--db`가 490.4MB, `--snapshot`이 77.1MB였습니다.
파일 크기는 각각 274.5MB, 218.8MB였습니다.
<a href="https://github.com/IndexPier/indexpier-bench/blob/44c94495b5fe597091057cbc7ca9433379155e78/results/standalone/cli.csv">명령별 측정값</a>에서 범위도 확인하세요.

<img src="./figures/cli.svg" alt="IndexPier 0.1.0a4로 문단 100만 개를 처리할 때의 명령별 메모리와 경과 시간.">

**파일 검색 범위**

CLI는 UTF-8 텍스트, 마크다운, 주요 소스 파일을 32줄씩 나눕니다. 결과에는
상대 경로, 1부터 시작하는 줄 범위, 점수와 첫 번째 비어 있지 않은 줄의 앞
140자가 나옵니다. 미리보기 줄에는 검색어가 없을 수 있습니다. `--json`은
구조화된 결과를 출력합니다. `--stdin`은 색인을 한 번만 열고 입력 한 줄마다
JSON 한 줄을 출력합니다.

숨김 경로, 심볼릭 링크, 주요 빌드·의존성 폴더는 제외합니다. 각 폴더에서
`.gitignore`와 `.indexpierignore`를 적용합니다. 상위 폴더에서 제외한 경로는
하위 규칙으로 복원하지 않습니다. `skipped`는 2MiB 초과, 잘못된 UTF-8,
널 바이트가 있는 대상 파일 수입니다. 지원하는 확장자는 <a href="../src/indexpier/_files.py">_files.py</a>에서 확인하세요.
제외 규칙 파일은 일반 파일일 때만 적용하며, 변경되면 해당 하위 폴더를 대조합니다.

CSV, TSV, LOG, INI, CFG, SQL, Proto, GraphQL은 텍스트로 읽습니다.
신뢰할 수 있는 PDF, XLSX, DOCX는 색인 전에 `python -m pip install '.[docs]'`로
선택 기능을 설치하세요. 파서가 없으면 경고하고 건너뜁니다. 원본과 추출문 모두
2MiB가 한도입니다. 줄 번호는 추출문 기준이며 원본 위치는 페이지, 시트·셀,
문단 번호로 표시합니다. OCR·수식 계산·워드 표 추출은 지원하지 않습니다.
파서가 같은 프로세스에서 실행되므로 출처가 불분명한 문서는 제외하세요.

Python은 `live.sqlite`에 분석된 단어를 저장합니다. CLI는 `files.sqlite`에
경로, 줄 범위와 미리보기도 저장합니다. 두 파일 모두 원문처럼 보호하세요.
공유 폴더나 Git 저장소에 색인을 올리지 마세요.

**개발과 검증**

설치 후 `python -m unittest discover -s tests`를 실행하세요. C++ 코드 변경
후에는 다시 설치하세요. IndexPier/indexpier-bench의 `1662530`에서 코어를
분리했습니다. 비교 실험과 원본 측정값은 해당 저장소에서 관리합니다.
반복 검색 시간과 별도로 색인 준비 시간, 메모리 사용량, 디스크 크기를 확인하세요.

<a href="../CONTRIBUTING.md">기여 방법</a> · <a href="./brand/README.md">프로젝트 이미지</a>
