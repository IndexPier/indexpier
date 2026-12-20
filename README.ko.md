<p align="center">
  <img src="./docs/brand/indexpier.jpg" width="100%" alt="IndexPier">
</p>

<p align="center"><strong>C++로 검색 순위를 계산하는 내장형 전문 검색엔진</strong></p>
<p align="center">
  <a href="./README.md">English</a> · <a href="./docs/guide.ko.md">사용 가이드</a> · <a href="https://github.com/IndexPier/indexpier-bench/blob/44c94495b5fe597091057cbc7ca9433379155e78/results/standalone/README.ko.md">벤치마크</a> · <a href="./CONTRIBUTING.md">기여 방법</a>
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
- **읽기 전용.** `freeze`로 특정 시점의 색인을 내보내세요. 검색어에 필요한 문서
  번호 목록만 그때그때 읽습니다. 변경 사항을 반영하려면 새 파일로 내보내세요.

```sh
indexpier freeze .indexpier/v1.sqlite
printf '복구\n東京\n' | indexpier search --snapshot .indexpier/v1.sqlite --stdin
```

기본 색인 폴더는 `.indexpier`입니다. 원본 폴더마다 `--db`로 별도의 색인 폴더를
지정하세요. CLI로 내보낸 파일에는 원본 폴더 경로와 미리보기가 포함됩니다.
색인 파일은 원문처럼 보호하세요.

**문단 100만 개를 처리할 때의 메모리와 시간**

<p align="center">
  <img src="./docs/figures/cli.svg" alt="최고 RSS와 경과 시간. 색인 생성 71.5MB, 7.58초. 내보내기 517.8MB, 4.24초. 편집용 검색 490.4MB, 1.31초. 읽기 전용 검색 77.1MB, 0.20초.">
</p>

Apple M4 한 대에서 IndexPier 0.1.0a4로 합성 파일 1,000개를 처리했습니다.
그래프는 각 명령을 네 번 실행해 구한 최고 메모리 사용량(RSS)과 경과 시간의
중앙값입니다. 검색 시간은 한 프로세스에서 **검색 768건**을 처리한 전체 시간이며,
프로세스 시작과 결과 출력도 포함합니다.

편집용 색인으로 검색할 때 최고 RSS는 **490.4MB**, 읽기 전용 파일로 검색할 때는
**77.1MB**였습니다. 단, 읽기 전용 파일을 만들 때는 **517.8MB**가 필요했습니다.
자주 수정하는 앱이라면 Python에서 색인을 열어 둔 채 여러 번 검색해 시작 비용을 줄일 수 있습니다.

<a href="https://github.com/IndexPier/indexpier-bench/blob/44c94495b5fe597091057cbc7ca9433379155e78/results/standalone/cli.csv">명령별 측정값</a> · <a href="https://github.com/IndexPier/indexpier-bench/blob/44c94495b5fe597091057cbc7ca9433379155e78/results/standalone/README.ko.md">측정 방법과 Lucene·Tantivy·SQLite FTS5 비교</a>
(벤치마크 저장소 접근 권한이 필요합니다.)

---

**비공개 알파 버전입니다.** 현재는 저장소에서 직접 설치합니다. 패키지 저장소에
배포하지 않았으며 공개용 라이선스는 아직 정하지 않았습니다. 지원 파일, 색인 갱신,
저장 용량 제한과 복구 방법은 <a href="./docs/guide.ko.md">사용 가이드</a>에서 확인하세요.
