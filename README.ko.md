<p align="center">
  <img src="./docs/brand/indexpier.jpg" width="100%" alt="IndexPier">
</p>

<p align="center"><strong>C++로 검색 순위를 계산하는 내장형 전문 검색엔진</strong></p>
<p align="center">
  <a href="./README.md">English</a> · <a href="./docs/guide.ko.md">사용 가이드</a> · <a href="https://github.com/IndexPier/indexpier-bench/blob/main/research/mapped-release.md">벤치마크</a> · <a href="./CONTRIBUTING.md">기여 방법</a>
</p>

내 컴퓨터에 있는 메모, 문서, 소스 코드를 검색합니다. Python이 검색어를 분석하고
C++17 확장 모듈이 점수를 계산해 순위를 매깁니다. 터미널과 로컬 대시보드에서는
파일 경로와 줄 범위, 미리보기를 볼 수 있습니다. Python API로는 문서 번호와 점수를
받습니다. 외부 서비스나 언어 모델 없이 실행됩니다.

**예제 메모 5개로 시작하기**

저장소를 새로 내려받은 뒤 최상위 폴더에서 실행하세요. macOS 또는 Linux에서
리틀 엔디언 CPython 3.10 이상, Python 개발 헤더, C++17 컴파일러가 필요합니다.

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install .
indexpier index examples/notes
indexpier search "복구"
```

```text
restore.md:1-2  1.2167  서울 리전의 백업을 복구합니다.
```

<a href="./examples/notes/restore.md">restore.md</a>의 1~2번째 줄에 검색어가 있습니다.
`1.2167`은 이번 검색에서 해당 문단이 받은 점수입니다. 같은 색인에서 `retry`,
`東京`, `上海`, `alertas`도 검색해 보세요. 원문에 있는 단어와 문자 조합을 찾으며
검색어를 다른 언어로 번역하지 않습니다.

**브라우저에서 검색하기**

`indexpier dashboard`를 실행하면 방금 만든 색인이 열립니다. 내 파일 없이
둘러보려면 `indexpier dashboard --demo`를 실행하세요. 예제 메모 10개로
별도의 임시 색인을 만듭니다.

<p align="center"><img src="./docs/figures/dashboard.ko.png" width="100%" alt="로컬 대시보드에서 백업을 검색한 결과와 파일 경로, 줄 범위, 색인 크기, 응답 시간"></p>

대시보드는 `127.0.0.1`에서만 연결을 받습니다. 터미널에 표시된 링크를 다른 사람에게
공유하지 마세요. 종료하려면 터미널에서 `Ctrl+C`를 누르세요.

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

저장소 또는
<a href="https://github.com/IndexPier/indexpier/releases/tag/v0.1.0a5">GitHub 사전 릴리스</a>에서 설치하세요.
가상환경에서 소스 패키지를 설치하려면
`python -m pip install https://github.com/IndexPier/indexpier/releases/download/v0.1.0a5/indexpier-0.1.0a5.tar.gz`를 실행하세요.
지원 형식과 복구 방법은 <a href="./docs/guide.ko.md">사용 가이드</a>에,
MIT 라이선스 전문은 <a href="./LICENSE">LICENSE</a>에 있습니다.
