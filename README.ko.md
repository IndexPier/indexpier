<p align="center">
  <img src="./docs/brand/indexpier.jpg" width="100%" alt="IndexPier">
</p>

<p align="center"><strong>C++로 검색 순위를 계산하는 내장형 전문 검색엔진</strong></p>
<p align="center">
  <a href="./README.md">English</a> · <a href="./docs/guide.ko.md">사용 가이드</a> · <a href="https://github.com/IndexPier/indexpier-bench/blob/main/research/mapped-release.md">벤치마크</a> · <a href="./CONTRIBUTING.md">기여 방법</a>
</p>

내 컴퓨터의 메모, 문서와 소스 코드를 검색합니다. AI에 보낼 결과의 크기를 정하면
관련 원문에 파일 경로와 줄 번호를 붙여 돌려줍니다. Python이 검색어를 분석하고
C++17 확장 모듈이 순위를 계산합니다. 키워드 검색에는 언어 모델이나 외부 검색
서비스가 필요 없습니다.

**예제 파일 20개로 시작하기**

macOS 또는 Linux에서 리틀 엔디언 CPython 3.10 이상, Python 개발 헤더와
C++17 컴파일러가 필요합니다. 대시보드의 색인 현황과 `context` 명령, MCP는
`main`에서 사용할 수 있습니다. v0.1.0a5에는 이 기능이 없습니다.

```sh
git clone https://github.com/IndexPier/indexpier.git
cd indexpier
python3 -m venv .venv
. .venv/bin/activate
python -m pip install '.[ai]'
indexpier context --demo --tokens 160 "백업"
indexpier dashboard --demo --tokens 160
```

데모는 폴더 8개에 있는 예제 파일로 임시 색인을 만듭니다. **최근 검색**에서
**백업**을 누른 다음 **AI에 보낼 문단**을 선택하세요. 검색 결과 6개 중 원문
3개와 경로, 줄 번호를 담은 JSON이 **129토큰**입니다. 질문과 도구 통신에
쓰는 토큰은 제외한 수치입니다.

<p align="center"><img src="./docs/figures/context.ko.png" width="806" alt="백업 검색 결과 6개 중 3개를 출처와 함께 담은 JSON이 160토큰 중 129토큰을 사용한 화면"></p>

MCP 클라이언트에서도 같은 읽기 전용 검색 도구를 쓸 수 있습니다.
<a href="./docs/guide.ko.md#agent">설정 가이드</a>에 클라이언트 설정과 폴더 연결 예시가 있습니다.
`[ai]` 옵션은 MCP와 토큰 계산기를 설치합니다. `--tokens`를 처음 쓰면
`o200k_base` 어휘 파일을 내려받을 수 있습니다.

**색인 현황 확인하기**

폴더별 파일 수와 문단 수를 확인하고 최근 검색을 다시 실행할 수 있습니다.
응답 시간, 프로세스 메모리와 색인 크기를 그래프로 표시합니다. 최근 검색은 현재
탭에만 남습니다. 데모는 예제 검색 6개를 실행합니다.

<p align="center"><img src="./docs/figures/dashboard.ko.png" width="100%" alt="응답 시간, 프로세스 메모리와 색인 크기 추이, 폴더별 색인 현황과 최근 검색 목록"></p>

대시보드는 `127.0.0.1`에서만 연결을 받습니다. 터미널 링크를 다른 사람에게
공유하지 마세요. 종료하려면 터미널에서 `Ctrl+C`를 누르세요.

**폴더 검색하기**

기본 설치(`python -m pip install .`)만 해도 아래 명령을 쓸 수 있습니다.
`--tokens`를 생략하면 `context`는 JSON을 UTF-8 기준 2,048바이트로 제한합니다.

```sh
indexpier index examples/notes
indexpier search "복구"
indexpier context --root examples/notes "복구"
```

```text
restore.md:1-2  1.2167  서울 리전의 백업을 복구합니다.
```

<a href="./examples/notes/restore.md">restore.md</a>의 1~2번째 줄에 검색어가 있습니다.
`1.2167`은 이번 검색에서 해당 문단이 받은 점수입니다. `retry`, `東京`, `上海`,
`alertas`도 검색해 보세요. 원문에 있는 단어와 문자 조합을 찾으며 검색어를
번역하지 않습니다. `indexpier dashboard`는 미리보기를 보여 줍니다. 원문 발췌를
허용하려면 `--root examples/notes`를 추가하세요.

**Python에서 검색하기**

```python
from tempfile import TemporaryDirectory
from indexpier import Index

texts = ["실패한 업로드를 재시도합니다.", "백업을 복구합니다."]
with TemporaryDirectory() as folder, Index(folder) as index:
    index.build(texts)
    hit = index.search("복구", limit=1)[0]
    print(texts[hit.document_id])  # 백업을 복구합니다.
```

원문은 애플리케이션에서 보관하세요. 문서 하나를 바꿀 때는 `replace`, `append`,
`delete`를 사용합니다. 여러 변경을 한 번에 저장하려면 `apply`를 사용하세요.

**색인 읽는 방식 선택하기**

- **편집용.** 파일을 수정한 뒤 `indexpier index examples/notes`를 다시 실행하세요.
  검색할 때 역색인 전체를 메모리에 올립니다. `--stdin`을 쓰면 한 프로세스에서
  여러 번 검색할 수 있습니다.
- **SQLite.** `freeze`로 내보낼 때 쓰는 기본 형식입니다. 검색어에 필요한
  문서 번호 목록을 읽어 캐시에 보관합니다.
- **Mapped.** `--format mapped`를 쓰면 파일에서 필요한 목록을 바로 읽습니다.
  운영체제가 파일을 메모리에 불러오고 관리합니다.
- **Compact.** `--format compact`를 쓰면 연속해서 나오는 단어 쌍의 긴 목록을
  압축합니다. 단어 쌍이 많으면 mapped보다 파일이 작아집니다. SQLite가
  더 작을 수도 있습니다.

```sh
indexpier freeze .indexpier/v1.sqlite
indexpier freeze .indexpier/notes.ipr --format compact
printf '복구\n東京\n' | indexpier search --snapshot .indexpier/notes.ipr --stdin
indexpier dashboard --snapshot .indexpier/notes.ipr
```

기본 색인 폴더는 `.indexpier`입니다. 원본 폴더마다 `--db`로 별도의 색인 폴더를
지정하세요. CLI로 내보낸 파일에는 원본 폴더 경로와 미리보기가 포함됩니다.
색인 파일은 원문처럼 보호하세요. 신뢰할 수 있는 파일만 열고, 변경 사항은
새 파일로 내보내세요. 검색 중인 파일을 덮어쓰면 프로세스가 종료될 수 있습니다.

**0.1.0a5의 검색 시간과 메모리 사용량**

공개 자료 8종에서 **질의 38,536개**를 검증했습니다. 각 운영체제에서 기존
엔진과 비교한 결과 문서 번호, 순위, 점수가 모두 일치했습니다. AI에 보낼
문단도 같아서 읽는 방식에 따른 추가 토큰 절감은 없었습니다.

- **Apple M4에서 합성 로그 100만 건 검색.** 프로세스 시작부터 첫 결과까지
  편집용은 873ms, compact는 51ms가 걸렸습니다. 검색 중 최고 메모리
  사용량은 각각 373MiB와 64MiB였습니다. 파일 크기는 compact가 116MiB,
  SQLite 스냅샷이 58MiB였습니다.
- **macOS에서 반복 검색.** 공개 자료 8종의 색인을 각각 열어 둔 채 한 번
  더 검색했습니다. 편집용은 0.683초, mapped는 1.707초, compact는 1.752초,
  SQLite는 2.004초가 걸렸습니다.
- **Linux 가상 머신에서 메모리 제한 후 검색.** 프로세스 그룹마다 32MiB로
  제한하면 같은 반복 검색에 compact는 3.33초, mapped는 6.60초가 걸렸습니다.
  64MiB에서는 mapped가 2.05초, compact가 2.20초였습니다.

시간은 세 회차의 중앙값이고 자료마다 별도 프로세스를 썼습니다. 합성 로그는
회차마다 질의 768개를 사용했습니다. 검색 메모리는 전체 회차 중 가장 큰
프로세스 상주 메모리(RSS)입니다. 내보내기는 따로 한 번 측정했습니다.
열린 색인에서 합성 로그 100만 건을 compact로 내보내는 데 0.40초가 걸렸고
최고 RSS는 404MiB였습니다. IndexPier Bench에서
<a href="https://github.com/IndexPier/indexpier-bench/blob/main/research/mapped-release.md">측정 방법과 원본 수치</a>를 확인할 수 있습니다.

---

**MIT 라이선스 · 알파 버전**

이전 버전은
<a href="https://github.com/IndexPier/indexpier/releases/tag/v0.1.0a5">GitHub 사전 릴리스</a>에서 받을 수 있습니다.
가상환경에서 소스 패키지를 설치하려면
`python -m pip install https://github.com/IndexPier/indexpier/releases/download/v0.1.0a5/indexpier-0.1.0a5.tar.gz`를 실행하세요.
지원 형식과 복구 방법은 <a href="./docs/guide.ko.md">사용 가이드</a>에,
MIT 라이선스 전문은 <a href="./LICENSE">LICENSE</a>에 있습니다.
