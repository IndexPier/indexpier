<p align="center"><img src="./docs/brand/avatar.png" width="64" height="64" alt="IndexPier"></p>
<p align="center"><strong>Contributing to IndexPier · 기여 방법</strong></p>
<p align="center"><a href="./docs/guide.md">User guide</a> · <a href="./docs/guide.ko.md">사용 가이드</a> · <a href="./docs/brand/README.md">Project artwork</a></p>

IndexPier is an alpha release under the <a href="./LICENSE">MIT license</a>.
You can write issues and pull requests in English or Korean.

IndexPier는 <a href="./LICENSE">MIT 라이선스</a>로 공개한 알파 버전입니다.
이슈와 풀 리퀘스트는 영어 또는 한국어로 작성해 주세요.

**Build and test · 빌드와 테스트**

Use little-endian CPython 3.10 or later, Python development headers and a
C++17 compiler on macOS or Linux. From the root of a clean checkout, run
the commands below. Reinstall after you change C++ code.

macOS 또는 Linux에서 리틀 엔디언 CPython 3.10 이상, Python 개발 헤더와
C++17 컴파일러가 필요합니다. 저장소 최상위 폴더에서 실행하세요.
C++ 코드를 수정하면 다시 설치하세요.

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -e .
python -m unittest discover -s tests
```

Use `python -m pip install -e '.[ai]'` to test the MCP client. To test
token counts, set `TIKTOKEN_CACHE_DIR` to a local cache directory. Run
`indexpier context --demo --tokens 160 backup` once to cache the vocabulary.

MCP 클라이언트를 테스트하려면 `python -m pip install -e '.[ai]'`로 설치하세요.
토큰 수를 테스트하려면 `TIKTOKEN_CACHE_DIR`에 로컬 캐시 폴더를 지정하고
`indexpier context --demo --tokens 160 backup`을 한 번 실행해 어휘 파일을 받으세요.

**Where to start · 코드 위치**

- <a href="./src/indexpier/cli.py">cli.py</a> · <a href="./src/indexpier/_files.py">_files.py</a> — Folder scans, line ranges and previews · 파일 탐색, 줄 범위와 미리보기
- <a href="./src/indexpier/_context.py">_context.py</a> · <a href="./src/indexpier/_agent.py">_agent.py</a> — Verified excerpts, result limits and MCP · 원문 대조, 결과 크기 제한과 MCP
- <a href="./src/indexpier/dashboard">dashboard/</a> — Local browser interface and response times · 로컬 검색 화면과 응답 시간 측정
- <a href="./src/indexpier/_analysis.py">_analysis.py</a> · <a href="./src/indexpier/_native.cpp">_native.cpp</a> — Terms and ranking · 검색어 분석과 순위 계산
- <a href="./src/indexpier/index.py">index.py</a> · <a href="./src/indexpier/_snapshot.py">_snapshot.py</a> — Edits and read-only exports · 색인 변경과 읽기 전용 파일 생성
- <a href="./src/indexpier/_mapped.hpp">_mapped.hpp</a> · <a href="./src/indexpier/_mapped_catalog.py">_mapped_catalog.py</a> — Mapped postings and file previews · 메모리 매핑 형식과 파일 미리보기
- <a href="./tests">tests/</a> · <a href="./examples/notes">examples/notes/</a> — Tests and sample texts · 테스트와 예제 문서

**Report a problem · 문제 제보**

Include the IndexPier version, operating system, Python version, command
and expected and actual results. Use a small example you can share. Replace
local paths and private text in output. Index files can contain both.

IndexPier 버전, 운영체제, Python 버전, 실행 명령과 기대한 결과, 실제 결과를
적어 주세요. 공유 가능한 짧은 예제를 사용하고 출력에서 개인 경로와 원문을
제거하세요. 색인 파일에도 경로와 원문 일부가 남을 수 있습니다.

**Propose a change · 변경 제안**

Describe the behavior you changed and the tests you ran. For performance
changes, compare the same input and queries. Report elapsed time and peak
resident memory for the affected step. Say whether you included startup.
Keep the English and Korean examples in sync when behavior changes.

달라지는 동작과 실행한 테스트를 적어 주세요. 성능을 비교할 때는 같은 입력과
검색어를 사용하세요. 바뀐 단계의 경과 시간과 최고 메모리 사용량(RSS)을 적고
시작 시간을 포함했는지 표시해 주세요. 사용법이 달라지면 한·영 예제도 함께 고쳐 주세요.
