# Mini Git

커밋 메타데이터, 브랜치, 그래프 탐색, 역색인 검색과 직접 구현한 정렬을 배우는 Python 프로그램이다. 저장소는 실행 중 메모리에만 존재하며 프로그램을 끝내면 사라진다. 파일 추적·스테이징·커밋별 파일 저장·내용 병합·영속 저장·네트워크 기능은 없다. `DIFF`만 외부 텍스트 파일 두 개를 읽어 독립적으로 비교한다.

## 실행과 구성

Python 3.10 이상과 표준 라이브러리만 사용한다. 프로젝트 디렉터리에서 실행한다.

```sh
python3 main.py
```

기존 정렬 측정 환경은 Python 3.14.6이다. P1 모듈 분리 후 기존 74개 테스트와 진입점·import·의존성 경계 검사는 Python 3.10에서 통과했다. 새로운 패키지 설치는 필요하지 않다.

- `main.py`: 실행 진입점.
- `mini_git/__init__.py`: 부수 효과나 재export가 없는 최소 패키지 표시.
- `mini_git/repository.py`: 불변 `Commit`, live mutable 상태를 소유하는 `Repository`와 모델 검증 helper.
- `mini_git/algorithms.py`: 파일 I/O 없는 그래프·검색·정렬·논리 줄 비교 함수.
- `mini_git/cli_protocol.py`: 고정 명령 규칙표·파서·불변 결과형·포매터.
- `mini_git/cli.py`: 명령 실행기·파일 읽기·REPL.
- `tests/`: 모델, 입력/출력, 그래프, 검색/정렬, 병합/파일 비교와 여러 기능을 잇는 통합 테스트.
- `tooling/benchmark_sort.py`: 두 정렬의 재현 가능한 입력·측정·정확성 검사를 담당한다.

`main`, `mini_git.repository`, `mini_git.algorithms`, `mini_git.cli_protocol`, `mini_git.cli`나 측정 도구 import는 입력·출력·REPL 시작 없이 조용히 끝난다. 공개 API는 해당 모듈에서 직접 import한다. 예를 들어 `from mini_git.repository import Repository`, `from mini_git.algorithms import merge_sort`, `from mini_git.cli_protocol import parse_command, format_result`, `from mini_git.cli import run_repl`을 사용한다. `mini_git.cli_protocol`의 명령·결과 자료형과 파서·포매터는 정의된 모듈 이름으로 pickle에 기록된다. 이전 루트 모듈(`repository`, `algorithms`, `cli_protocol`, `cli`)의 import 경로나 pickle 전역 이름의 호환성·마이그레이션은 보장하지 않는다. 호환용 shim 없이 새 pickle은 `mini_git.*` 정의 경로를 사용한다. 실행에 필요한 일반 import 이름은 `mini_git.cli`에서 우연히 접근 가능할 수 있다. `main`은 호환성 재export 모듈이 아니다. 모델 함수는 성공 데이터를 반환하고 포매터가 문자열을 만들며 `run_repl`이 stdin/stdout/stderr를 맡는다. 정상 종료는 `None`을 반환하고 KeyboardInterrupt와 예상하지 못한 오류는 호출자에게 전달한다. 실행 진입점 `main`이 진단과 프로세스 종료 코드를 맡는다.

## 커밋, 브랜치와 생성 준비

커밋은 `hash`, `message`, `author`, UTC `timestamp`, 순서 있는 `parents`, 생성 `sequence`를 담는 불변 노드다. ID는 세션마다 `c0000000000000001`부터 증가하는 `c` + 16자리 소문자 hexadecimal이며 최대값은 `cffffffffffffffff`다. 세션 사이 같은 ID는 가능하다. timestamp는 `YYYY-MM-DDTHH:MM:SS.ffffffZ`이고 시계가 같거나 뒤로 가도 생성 sequence로 동률을 구분한다.

브랜치는 커밋을 복제하지 않고 tip ID를 가리킨다. HEAD는 현재 브랜치 **이름**을 가리키는 symbolic 상태다. `INIT` 직후 `main`의 tip은 없는 unborn 상태이며 첫 `COMMIT`은 부모가 없고 이후 커밋은 현재 tip 하나를 부모로 갖는다. `BRANCH`는 현재 tip을 공유하고 `SWITCH`는 HEAD만 바꾼다. 첫 커밋 전 새 브랜치 생성은 거부한다. 작성자는 세션 INIT 사용자로 고정되고 작성자 변경 명령은 없다.

새 노드는 기존의 서로 다른 부모만 참조하며 기존 노드/edge를 바꾸지 않는다. 새 노드에서 이미 있는 노드로만 부모 연결을 추가하므로 cycle이 생길 수 없고 DAG를 유지한다. 병합은 두 부모를 가지지만 탐색 함수 자체는 부모 수를 두 개로 제한하지 않는다.

모델은 입력·부모·초기화·용량 검사, clock·Commit·메시지 token 준비를 마친 뒤 live mappings와 set postings를 갱신한다. 이 준비 단계의 실패와 정상 거부는 사용자·HEAD·브랜치·모든 커밋 필드·두 역색인·다음 ID를 보존한다. 성공 no-op과 읽기 조회도 상태 전체를 바꾸지 않는다. 갱신 도중 임의 할당 실패나 비동기 중단에 대한 rollback은 제공하지 않는다. 생성 성공 뒤 stdout 쓰기 실패도 커밋을 되돌리지 않는다.

## 입력 문법과 명령

입력 한 줄은 POSIX `shlex.split(..., comments=False)`로 분해한다. 공백이 있는 인자는 작은따옴표나 큰따옴표로 묶고 backslash는 POSIX shlex 규칙을 따른다. shell 실행·변수 확장·주석 처리를 하지 않으므로 `#`, `$`, backtick은 일반 문자다. 줄바꿈은 입력 명령의 경계다.

명령 verb만 대소문자를 무시한다. 옵션 이름과 `date`, `author`는 소문자 정확 일치다. 이름·작성자·메시지·경로의 원형, 대소문자, 앞뒤 공백은 보존하되 공백뿐인 값, 빈 값, Unicode `Cc` 제어문자는 거부한다. Unicode와 따옴표를 쓸 수 있고 브랜치 이름에 실제 Git ref 규칙을 추가하지 않는다. 브랜치와 hash는 서로 다른 참조이며 hash prefix 조회는 없다.

| 명령 | 인자와 동작 |
|---|---|
| `INIT <user>` | 인자 1개, 세션 사용자와 unborn main 초기화; 반복 INIT 거부 |
| `COMMIT <message>` | 인자 1개, 현재 tip을 부모로 새 메타데이터 커밋 |
| `BRANCH <name>` | 인자 1개, 현재 tip으로 새 브랜치; 중복 이름 거부 |
| `SWITCH <name>` | 인자 1개, 정확한 브랜치 이름으로 HEAD 변경; 현재 이름이면 성공 no-op |
| `LOG` | 전체 저장소를 부모 우선으로 출력 |
| `LOG --sort-by=date` | 전체 저장소를 `(timestamp, sequence)` 오름차순으로 출력 |
| `LOG --sort-by=author` | 전체 저장소를 `(author, sequence)` Unicode code point 오름차순으로 출력 |
| `PATH <hash1> <hash2>` | 인자 2개, 부모 연결을 무방향으로 본 최단 경로 |
| `ANCESTORS <hash>` | 인자 1개, 자신을 제외한 모든 조상을 중복 없이 출력 |
| `SEARCH <query>` | 인자 1개, split/lower로 얻은 정확 token들의 AND 검색 |
| `SEARCH -- <query>` | 옵션 해석을 끝내고 인자 1개를 literal keyword로 검색 |
| `SEARCH --author=<name>` | 옵션 토큰 1개, 작성자 원형 정확 일치 검색 |
| `MERGE <branch>` | 인자 1개, 현재/대상 tip의 순서 있는 두 부모 메타데이터 커밋 |
| `DIFF <file1> <file2>` | 인자 2개, 외부 UTF-8 파일의 줄 단위 LCS 비교; INIT 불필요 |
| `EXIT` 또는 `QUIT` | 인자 없음, 종료; INIT 불필요 |

LOG/SEARCH만 옵션을 해석한다. `SEARCH --author="Alice Kim"`은 한 토큰이지만 `SEARCH --author Alice`, 옵션+query, 중복 옵션, `LOG --sort-by=DATE`는 `Invalid args`다. 따옴표로 `"--unknown"`을 감싸도 SEARCH의 예약 옵션 해석을 피할 수 없다. `SEARCH -- "--fix"`, `SEARCH -- "--author=Bob"`, `SEARCH -- --`는 각각 그 문자열을 keyword로 검색한다. 구분자 뒤에는 비어 있지 않은 query 문자열 정확히 하나만 허용하며, 여러 단어는 `SEARCH -- "PAYMENT login"`처럼 묶는다. 구분자는 SEARCH에서만 해석한다. 공개 `Command`의 두 필드는 유지하며 literal 모드의 `arguments`는 `("--", query)`다. 다른 명령에서는 `COMMIT --fix`, `BRANCH --author=x`처럼 옵션 모양 값도 일반 문자열이다.

LOG와 SEARCH는 현재 브랜치 도달 범위가 아닌 **전체 저장소**를 조회한다. keyword는 `message.split()`의 각 token을 `.lower()`한 집합으로 만들며 구두점을 제거하지 않는다. `login`과 `login,`은 다르다. query도 같은 방법으로 중복을 없애 교집합을 구하므로 `SEARCH "payment login login"`은 login과 payment를 모두 포함한 커밋을 찾는다. 단어 순서/연속 구문/부분문자열 검색이 아니다. 작성자 검색과 브랜치 이름은 case-sensitive다.

### 실행 예

다음 블록은 stdin에 넣을 입력이다. 프로그램은 입력을 echo하지 않는다. 프롬프트는 입력을 시도할 때마다 stdout에 `mini-git> `를 flush한다.

```text
INIT Alice
COMMIT "login root"
BRANCH feature
COMMIT "main work"
SWITCH feature
COMMIT "feature work"
SWITCH main
MERGE feature
PATH c0000000000000002 c0000000000000003
ANCESTORS c0000000000000004
EXIT
```

stdout 예시는 다음과 같다. `<UTC1>`, `<UTC2>`, `<UTC3>`는 실행 때 정해지는 실제 6자리 소수 UTC timestamp의 표시용 placeholder이며 프로그램이 그대로 출력하는 문자열이 아니다. ID는 새 세션에서 이 입력 순서대로 결정된다.

```text
mini-git> Initialized repository.
Current branch: "main"
Current user: "Alice"
mini-git> Committed c0000000000000001 on "main": "login root"
mini-git> Created branch: "feature"
mini-git> Committed c0000000000000002 on "main": "main work"
mini-git> Switched to branch: "feature"
mini-git> Committed c0000000000000003 on "feature": "feature work"
mini-git> Switched to branch: "main"
mini-git> Committed c0000000000000004 on "main": "Merge branch \"feature\" into \"main\""
mini-git> Path: c0000000000000002->c0000000000000001->c0000000000000003
mini-git> commit c0000000000000001 author="Alice" timestamp=<UTC1> message="login root"
commit c0000000000000002 author="Alice" timestamp=<UTC2> message="main work"
commit c0000000000000003 author="Alice" timestamp=<UTC3> message="feature work"
mini-git> ␠
```

위 예시의 마지막 `␠`는 실제 프롬프트의 마지막 공백 한 글자를 눈에 보이게 표시한다. 그 뒤에는 줄바꿈이 없다.

일반 커밋 행은 `commit H author=Q(author) timestamp=T message=Q(message)`이고 사용자 문자열·파일 줄은 `json.dumps(..., ensure_ascii=True)`의 Q로 표시한다. Unicode는 `\u....`, 따옴표와 제어문자는 escape되어 출력 행 경계를 보존한다. 기본 LOG가 비면 `No commits`, SEARCH가 비면 `No matches`, root의 조상이 없으면 `No ancestors`, 유효하지만 단절된 PATH는 `No path`다. 같은 노드의 PATH는 그 hash 하나다. 없는 hash는 빈 결과 대신 오류다.

### 오류, 출력 채널과 종료

명령 오류는 stderr에 한 줄을 쓰고 다음 입력을 받는다. 실패한 명령의 성공 결과는 stdout에 없지만 이미 출력한 프롬프트는 남는다. 빈/공백 줄은 프롬프트 이후 결과 없이 넘어간다. 정상 EXIT/QUIT와 EOF는 종료 코드 0이고 이전 명령 오류가 있어도 정상 종료 코드는 0이다. EOF를 확인하는 마지막 입력 시도에도 프롬프트가 생긴다. 실행 진입점에서 KeyboardInterrupt는 stderr `Interrupted`와 코드 130, 예상하지 못한 내부/I/O 오류는 traceback 대신 `Internal error`와 코드 1로 종료한다. `run_repl`을 직접 호출하면 정상 종료는 `None`이며 이 예외들은 원래 예외 그대로 전달된다.

| 상황 | stderr 한 줄 |
|---|---|
| 알 수 없는 verb | `Unknown command: Q(original_verb)` |
| arity/옵션/빈 값/제어문자/따옴표·escape 오류 | `Invalid args` |
| 초기화 전 저장소 명령 | `Repository not initialized` |
| 반복 INIT | `Repository already initialized` |
| 중복 BRANCH | `Branch already exists: Q(name)` |
| 없는 브랜치 / 커밋 | `Unknown branch: Q(name)` / `Unknown commit: Q(hash)` |
| 첫 커밋 전 BRANCH 또는 unborn MERGE | `No commits yet` |
| 최대 ID 다음 생성 | `Hash space exhausted` |

파싱·arity·옵션·문자열 검증이 초기화/참조 검사보다 먼저다. BRANCH는 중복 이름을 unborn 검사보다 먼저 본다. PATH는 첫 hash부터 검증한다. MERGE는 대상 존재, 현재/대상 unborn, no-op 순서로 검사한다. 한 명령에서는 첫 해당 오류만 출력하며 다음 정상 COMMIT은 실패가 없었던 다음 ID를 사용한다.

## MERGE의 의미

서로 다른 유효 tip이면 현재 tip을 첫 부모, 대상 tip을 둘째 부모로 새 커밋을 만든다. 대상이 현재의 조상이거나 반대 조상 관계여도 fast-forward 없이 두 부모를 만든다. message는 정확히 `Merge branch Q(target) into Q(current)`이며 작성자는 INIT 사용자다. 현재 브랜치만 새 tip으로 전진하고 두 역색인을 함께 갱신한다. 부모 연결은 새 노드의 `Commit.parents`에만 저장하며, PATH는 조회할 때 이를 이용해 임시 무방향 인접정보를 구성한다.

같은 브랜치나 같은 tip이면 `Already up to date` 성공 no-op이고 allocator·clock·상태를 바꾸지 않는다. tip이 unborn이면 이 no-op 판정보다 먼저 `No commits yet`다. 이는 파일 내용을 합치는 Git merge가 아니라 메타데이터 DAG 병합이다.

## DIFF의 줄·파일 규칙

경로는 실행 cwd 기준 상대 경로나 절대 경로다. regular file로 해석되는 symlink는 허용한다. 파일은 strict UTF-8로 전부 읽는다. BOM U+FEFF와 U+2028은 내용으로 남긴다. CRLF/CR을 LF로 정규화하고 마지막 LF **한 개**만 terminator로 제거해 나머지 빈 줄을 보존한다.

| 파일 내용 | logical lines |
|---|---|
| 빈 파일 | `[]` |
| `a`, `a\n`, `a\r\n` | `["a"]` |
| `a\n\n` | `["a", ""]` |
| `\n` | `[""]` |

직접 suffix-LCS 표로 최대 공통 부분 수열을 찾는다. 현재 줄이 같으면 common을 먼저 소비하고, 다르면 남은 LCS 길이가 큰 쪽을 따른다. 길이 동률은 old 삭제를 먼저 소비한다. old/new 각각의 원래 순서는 보존한다. 출력은 common `  Q(line)`, 삭제 `- Q(line)`, 추가 `+ Q(line)`이다. old가 `a,b,a`, new가 `a,a,b`이면 다음과 같다.

```text
  "a"
- "b"
  "a"
+ "b"
```

같은 비어 있지 않은 파일도 common 전부를 출력하고 **양쪽 모두 빈 파일일 때만** `No differences`다. 마지막 개행 유무는 차이로 출력하지 않는다. 예를 들어 empty와 LF 하나의 비교는 `+ ""`다.

첫 파일을 읽은 뒤 둘째 파일을 읽는다. missing/non-file/permission/UTF-8/기타 OSError는 각각 `File not found: Q(path)`, `Not a file: Q(path)`, `Permission denied: Q(path)`, `Invalid UTF-8: Q(path)`, `Cannot read file: Q(path)`다. 사전 검사 뒤 실제 open/read에서 생기는 race도 같은 분류로 처리한다. 양쪽 읽기와 비교가 끝나기 전 결과를 출력하지 않으므로 둘째 파일 실패에도 첫 파일 common 같은 부분 결과를 내보내지 않는다. 입력 파일과 저장소는 바뀌지 않는다.

큰 입력을 임의로 자르거나 제한하지 않는다. 전체 LCS table은 `(m+1)×(n+1)` cells이며 큰 파일에서 시간·메모리가 크게 증가한다. 내용 병합이나 커밋별 파일 비교는 아니다.

## 탐색·역색인·정렬의 동작과 비용

아래 비용은 일관된 DAG와 평균 hash lookup, 기본 cell/참조 연산을 기준으로 한다. 문자열 hash/비교·key 호출·메시지 처리와 출력 문자 수 비용은 별도로 포함해야 한다. `N,E`는 전체 노드/부모 edge 수, `A,E_A`는 도달 조상/edge, `C,R`은 검색 후보 수와 범용 helper에서 검사한 **모든** 후보 parent 참조 수, `L`은 완성 경로 문자열의 최대 문자 수다.

| 기능 | 핵심 알고리즘과 비용 |
|---|---|
| 기본 LOG | 정상 Repository의 삽입 순서로 반환한다. 생성 sequence는 유일하게 증가하고 부모는 자식보다 먼저 공개되므로 기존 Kahn 순서와 같다. `O(N)` 시간과 결과 공간. |
| ANCESTORS | 모든 parent 방향 도달 집합을 모아 자신 제외·중복 제거 후 정상 Repository에서는 직접 merge sort로 sequence 순서를 구한다. `O(A+E_A+A log A)` 시간, `O(A+E_A)` 임시 공간(도달 집합·pending parent 참조·정렬 배열). |
| PATH | 부모 edge를 무방향 adjacency로 만들고 전체 도달 component의 BFS 거리와 최선의 다음 hop만 저장한다. 후보가 여럿일 때만 전체 남은 경로 문자열을 잠시 구성·비교한다. 그래프/BFS `O(N+E)` + 구성/비교 최악 `O(E×L)` 시간; 추가 공간 `O(N+E+L)` (`L`: 임시 완성 경로의 최대 문자 수). 모든 경로를 열거하지 않는다. |
| SEARCH | query split/lower/dedup·문자열 hash + 가장 작은 posting 복사/교집합 + 정상 Repository의 후보 lookup/sequence merge sort `O(C+C log C)`. 공간은 복사한 posting과 `O(C)` 정렬 결과/임시 배열. 전체 commits의 iterate/items/values/len이나 비후보 lookup 없이 동작한다. 없는 posting은 즉시 empty다. |
| author SEARCH | 원형 author hash/정확 posting 조회 + 위 후보 정렬 비용. 대소문자 normalization이나 전체 저장소 scan이 없다. |
| 옵션 LOG | 전체 N개를 복사하고 직접 merge sort로 `(timestamp, sequence)` 또는 `(author, sequence)` 오름차순 정렬한다. 선택키 우선이므로 부모보다 자식이 먼저일 수도 있다. |
| DIFF | 입력 읽기/decoding + `(m+1)(n+1)` cells와 줄 equality 계산 + `O(m+n)` rows 생성. 줄 equality에는 문자열 길이 비용이 추가된다. full table + 입력/출력 문자 저장이 필요하며 한쪽 empty여도 배열·출력 비용이 있다. |

PATH의 동률은 최소 edge 수 경로의 **완성 `H1->H2->...` 문자열** 사전순이다. 이웃 hash만 정렬하면 충분하지 않다. 합성 예에서 `a`는 `a!`보다 먼저지만 `s->a!->t`는 `s->a->t`보다 작다(`!`가 separator `-`보다 작음). 구현은 거리 감소 edge의 후보가 경쟁할 때 선택된 hop을 따라 전체 남은 경로를 반복문으로 구성·비교해 가변 길이/common-prefix/Unicode 및 separator가 포함된 ID에서도 올바른 결과를 고른다. 후보가 하나면 비교 문자열을 만들지 않고 다음 hop만 저장하며, 노드별 suffix 문자열은 보관하지 않는다. 최악 시간은 선형이라고 보장하지 않는다.

SEARCH의 token AND는 가장 작은 posting부터 후보를 좁힌다. 정상 Repository는 후보 ID만 읽고 자체 안정 merge sort로 sequence를 정렬한다. 부모 조회나 전체 저장소 검사는 필요하지 않으며 모든 유도 부분집합에서도 기존 Kahn 순서와 같다. 비후보 수가 늘어도 후보 조회 수는 늘지 않지만 posting 교집합과 후보 정렬 비용이 있으므로 검색 전체가 상수 시간은 아니다. 출력 Q 렌더링과 총 문자 수도 별도다.

이 빠른 경로는 `Repository` 명령 실행에 명시적으로 적용한다. 범용 `topological_order`와 `search_keywords`/`search_author`/`ancestors`의 기본 동작은 기존 Kahn 유도 DAG 순서를 유지한다. 합성 그래프의 역전된 sequence, 같은 sequence와 가변 길이 hash에서도 부모 우선과 available `(sequence, hash)` 동률 처리가 보존된다. ready 노드의 최소 키 선택은 직접 구현한 private list 기반 binary min-heap의 push/pop으로 수행한다. 범용 전체 순서는 `O(N+E+N log N)` 시간·`O(N+E)` 공간, 후보 순서는 `O(C+R+C log C)` 시간·`O(C+R)` 공간이다. 정상 상태를 아는 호출자는 선택적 `order=creation_order`를 넘길 수 있으며 이 함수는 임의 그래프의 불변식을 검사하지 않는다.

### 안정 정렬

둘 다 새 리스트를 반환하고 원본 입력을 바꾸지 않는다. 동일하고 일관된 key에 대해 동률은 입력 상대 순서를 유지한다. 표준 `sorted()`/`.sort()`나 그래프 전용 라이브러리를 사용하지 않고 직접 구현한다.

| 정렬 | 비교/이동 수 | 메모리와 key 비용 |
|---|---|---|
| merge sort | 평균·최악 `O(n log n)` | 입력 copy/장식과 key 계산 n회; live 임시 배열 `O(n)`, 재귀 stack `O(log n)`. equal key에서 왼쪽을 먼저 선택해 안정성 유지. |
| insertion sort | best `O(n)`, 평균·최악 `O(n²)` | 반환 copy `O(n)` 외 상태 `O(1)`. 이번 삽입 key는 한 번, 선행 key는 비교마다 다시 계산하므로 key 호출·문자열 비교 비용을 더해야 한다. 같을 때 이동하지 않아 안정성 유지. |

### 상태 생성 비용

hash→commit 조회는 평균 hash lookup이다. 저장소는 live mutable dict와 set postings를 직접 소유한다. COMMIT/MERGE는 전체 mapping이나 기존 posting을 복사하지 않고 새 hash를 add한다. 메시지 split/lower/hash, 부모·문자열 validation과 새 token 수에 비례하는 비용은 남는다. BRANCH는 tip 하나를 추가하고 SWITCH는 HEAD를 변경한다. Commit과 parents는 불변이다.

| 모델 API | 현재 계약 |
| --- | --- |
| user/head/branches/commits/keyword_index/author_index/next_sequence | 직접 접근 가능한 현재 상태; mapping과 posting 별칭은 이후 변경을 관찰한다. 호출자는 저장소 소유 값을 직접 변경하지 않아야 한다. |
| RepositorySnapshot / snapshot() | 제거됨; 시점별 불변 snapshot API나 호환 shim은 제공하지 않는다. 저장소를 저장해 두던 호출자는 필요한 값을 직접 분리해야 한다. |
| 생성 실패 | 입력·부모·초기화·용량 검사와 clock/Commit/token 준비를 모든 저장소 쓰기보다 먼저 수행한다. 이 단계의 실패와 정상 거부는 상태 및 다음 ID를 보존한다. |
| 생성 중 내부 실패 | in-place update 중 임의 메모리 할당 실패·비동기 중단의 rollback 또는 동시 접근 안전성은 보장하지 않는다. |

기존 snapshot 클래스 import/pickle 및 _state/_readonly/_seal_owned 내부 접근은 더 이상 지원하지 않는다. Repository 인스턴스의 pickle 호환성은 제공하지 않는다. 모듈 import는 저장소를 생성하거나 입력을 읽지 않는다.

## 개발 도구

실행은 표준 라이브러리만 사용한다. 개발 시 Python 3.10 이상에서 별도 가상환경에 고정된 Ruff를 설치한다.

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements-dev.txt
ruff check --no-cache .
ruff format --check --no-cache .
PYTHONDONTWRITEBYTECODE=1 python -m unittest discover -s tests -p 'test_*.py'
```

변경 후 `ruff check --fix --no-cache .`로 안전한 lint 수정과 import 정렬을 적용하고 `ruff format --no-cache .`로 포맷한다. 이후 위 검사와 테스트를 다시 실행한다. 설정은 Python 3.10 문법, 88자 줄 길이와 Ruff 권장 E4/E7/E9/F 및 I 규칙을 사용한다. LOG 정렬키 lambda 두 곳만 callable metadata를 유지하기 위해 E731을 줄 단위로 예외 처리한다.

## 테스트와 측정

프로젝트 root에서 전체 테스트를 실행한다.

```sh
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -p 'test_*.py'
```

현재 loader 기준 98개 테스트는 불변 모델/allocator, parser·출력 채널, 특수 DAG의 최단 경로 동률, 후보-only 검색, 정렬 안정성, MERGE·파일/error race와 측정 protocol을 검사한다. 통합 세션은 divergent branch→merge→LOG/PATH/ANCESTORS/두 검색/두 옵션 정렬/DIFF→오류 회복/다음 ID를 연결하며 실제 root subprocess에서 Unicode·따옴표·no echo·부분 DIFF 출력 없음·QUIT/EOF도 확인한다.

측정 결과는 프로젝트 밖의 파일로 생성한다. 다음은 POSIX 환경의 외부 경로 예시이며 다른 환경에서는 존재하는 외부 디렉터리의 파일 경로를 지정한다. JSON에는 입력 digest, 환경, 원시 5회 값, 중앙값과 정확성 결과가 들어간다. 이 생성 파일은 소스 파일이 아니다.

```sh
python3 tooling/benchmark_sort.py --output /tmp/mini-git-benchmark.json
```

프로토콜은 `Random(20261006)` **하나**를 사용해 크기100→1000→5000, 각 크기에서 random→ascending→descending→duplicate-heavy 순서로 12개 dataset을 만든다. random은 n개 `randrange(0,10*n)`, ascending은 `range(n)`, descending은 `range(n-1,-1,-1)`, duplicate-heavy는 n개 `randrange(0,10)`이다. 입력 digest는 compact JSON integer list UTF-8의 SHA-256이다.

각 dataset/정렬에 warmup1회·measured5회다. warmup과 measured0/2/4는 merge→insertion, measured1/3은 insertion→merge다. 매 실행 같은 원본의 fresh copy를 준비하고 `perf_counter_ns()`는 **정렬 호출만** 잰다. 입력 생성·fresh copy·검증·출력은 timing 밖이고 정렬 함수 자체의 copy/할당은 안에 포함한다. 검증은 nondecreasing order, Counter multiset 동등, 별도 tag fixture의 안정성이다. 어느 정렬이든 실패하면 dataset 전체를 invalid로 표시하고 양쪽 median은 null이다. 중앙값은 `samples = insertion_sort(raw_ns)`로 측정값을 정렬한 뒤 `samples[len(samples)//2]`로 구한다. 측정 횟수는 5회로 고정되어 있어 가운데 세 번째 값이다.

### 실제 관측 중앙값

관측 시각 UTC `2026-10-07T01:51:10.219360+00:00`. Python3.14.6, Clang21.0.0, Darwin/macOS27.0, arm64, CPU 식별 값 `arm`에서 실행했다. 구체 CPU 모델은 이 값만으로 특정하지 않는다. 아래 12개 dataset 모두 양쪽 정확성 검증이 유효했다. 단위는 **ns**, 각 칸은 measured5회의 중앙값이며 원값은 실행마다 달라진다.

| 크기 | 분포 | merge 중앙값(ns) | insertion 중앙값(ns) |
|---|---|---:|---:|
| 100 | random | 78500 | 119625 |
| 100 | ascending | 57166 | 8083 |
| 100 | descending | 61167 | 243209 |
| 100 | duplicate-heavy | 73166 | 112167 |
| 1000 | random | 982542 | 14096000 |
| 1000 | ascending | 687875 | 85666 |
| 1000 | descending | 720792 | 27166917 |
| 1000 | duplicate-heavy | 928375 | 12778958 |
| 5000 | random | 5966125 | 381976292 |
| 5000 | ascending | 3925417 | 443959 |
| 5000 | descending | 4349167 | 741022875 |
| 5000 | duplicate-heavy | 5671167 | 328543542 |

이 환경에서는 ascending에서 삽입 정렬의 이동이 거의 없어 작은 상수가 드러났고, random/descending/duplicate-heavy의 큰 입력에서는 이차 비용이 커졌다. 이는 이번 입력·환경·실행의 관측이다. 항상 한 알고리즘이 빠르거나 특정 배수 이상이어야 한다는 보장은 없다. clock 해상도, OS scheduling/cache, CPU 및 Python 구현 차이가 영향을 준다. 실제 결과 비교에는 동일 입력 digest·timing 범위·정확성·실행 환경을 함께 확인한다.
