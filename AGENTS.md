# 전자신고

양도석사가 만든 신고 파일(.01·.Y13)을 홈택스·위택스에 제출하는 프로그램이다. 2026-10-27 양도석사에서 분리했다. 신고 파일을 만들거나 고치는 일은 양도석사 저장소(`..\양도석사`) 몫이며 이 저장소는 양도석사 코드를 import하지 않는다.

## 구조

```text
전자신고/
├── 전자신고.cmd · run.pyw         → 실행(더블클릭, 둘 중 아무거나)
├── main.py · setup.ps1 · vault_link.py → 진입점(양도석사가 인수와 함께 실행)·최초 준비·공통 로그인 금고 연결
├── runtime_env.py                  → 브라우저 조작용 전용 환경(.venv) 찾기·점검. 없거나 판이 다르면 시작 전에 멈춤
├── submit_ui/                      → 시작 창과 홈택스·위택스·일괄 신고·수임동의 신청 창(PySide6, .venv)
├── hometax/                        → 홈택스 브라우저 조작·스캔 나누기(전용 환경 .venv의 Playwright·pymupdf). hometax/AGENTS.md
├── wetax/                          → 위택스 브라우저 조작(Python + Node). Ego Lite 검증·Chrome 제출
├── submit_guard/                   → 제출 계열 단추 잠금·첫 실제 제출 전 인증서 확인(판정 규칙 rules.json, Node도 읽음)
├── tests/                          → 가상 자료 검사(pytest, node --test)
└── docs/                           → 결정 0011·0016·0029, 제출 검증표, 파일명변경기 넘겨받기 약속(handoff-renamer.md)
```

## 반드시 지킬 사항

- 실제 제출은 되돌릴 수 없다. 에이전트가 직접 실행할 때는 제출 전에 사용자 승인을 받는다. 가상·시험 자료는 제출하지 않는다. 다른 고객의 신고내역은 조회만 하고 삭제 요청·재제출을 하지 않는다.
- 아이디·비밀번호·인증서 비밀번호는 공통 로그인 금고(`JHLoginVault`, Windows DPAPI)로만 다룬다. 값을 출력·기록·캡처·명령 인수에 넣지 않는다. 에이전트는 평문 비밀번호 파일을 읽거나 로그인 칸에 직접 입력하지 않고 항목 이름과 로그인 명령(`py -m hometax.login login`, `py -m wetax.login login`)만 사용한다.
- 로그인 정보의 원본은 공통 로그인 금고(`JHLoginVault`, `%LOCALAPPDATA%\JHLoginVault\`)이며, 재제출 방지 이력 위치(`%LOCALAPPDATA%\yangdoseoksa\`)만 고정한다. 과도기에는 기존 `hometax_credentials.json`·`wetax_credentials.json`(DPAPI 엔트로피 `yangdoseoksa-wetax` 등)을 이중 읽기로 지원하며, 옛 저장 파일은 금고 값으로 실제 로그인에 성공한 뒤 사용자 확인을 받아 정리하고 자동 삭제하지 않는다.
- 양도석사가 쓰는 실행 인수 `main.py hometax|wetax|batch [--tax 세목] [파일...]`을 바꾸면 양도석사 `yangdoseoksa/submit_launcher.py`도 함께 바꾼다(`tests/test_main_window.py`).
- 실제 고객 신고 파일·접수증·납부서를 Git에 넣지 않는다.
- 신고 파일을 읽는 바이트 자리, 저장 폴더, 접수증·납부서 이름, 실패 때의 행동은 [넘겨받기 약속](docs/handoff-renamer.md)을 따른다. 「제출」 단추는 기본으로 사용자가 누른다(`--auto-submit`은 명시적 선택).
- 제출은 사용자만 한다(2026-12-18). 프로그램은 제출 계열 단추·제출 확인 창·로그인 뒤 제출 전자서명을 `submit_guard`로 잠그고, 사용자 전용 Windows 확인 창(제목 「사용자 전용 확인」)에서 「예」를 받을 때만 푼다. 실제 제출 흐름은 처음 쓰는 공동인증서(NPKI 공개 인증서의 이름·발급자·만료일)를 같은 창으로 확인받는다. **AI는 이 제출 확인 창과 인증서 확인 창의 「예」를 절대 누르지 않는다(화면 조작 도구로도). 뜨면 멈추고 보고한다.** 잠금을 풀 플래그·환경변수를 만들지 않고, 페이지 스크립트로 누르는 코드(`el.click()`)로 잠금을 돌아가지 않는다.
- 수임동의 신청(`hometax/engagement.py`, [결정 0029](docs/decisions/0029-hometax-engagement-consent.md))의 등록 요청 단추와 「신청하기」도 사용자만 누른다. AI는 화면 조작 도구로도 누르지 않는다. 고객 주민등록번호를 명령 인수·파일·로그·화면 캡처에 남기지 않는다.
- 홈택스·위택스 조작은 이 폴더의 `.venv`에서만 돈다(`runtime_env.py`, 2026-12-23). PC의 기본 파이썬(`py`)에 패키지를 설치하거나 판을 바꾸지 않고, 기본 파이썬으로 넘어가는 길을 만들지 않는다. `py -m hometax.…`·`py -m wetax.…` 명령은 `.venv`로 한 번 다시 실행된다.
- 세부 규칙은 `hometax/AGENTS.md`(홈택스 화면 알림·대기·요소 ID·실행 기록)를 따른다.

## 검증

`.\.venv\Scripts\python.exe -m pytest -q`, `.\.venv\Scripts\python.exe -m ruff check .`, `node --test tests/wetax_runtime.test.mjs tests/wetax_chrome.test.mjs tests/wetax_stale_result.test.mjs tests/wetax_submit_states.test.mjs`. 실제 Chrome(헤드리스, 가짜 페이지) 잠금 시험 `tests/test_submit_guard_browser.py`도 `.venv`에서 함께 돈다(Playwright가 없는 CI에서는 건너뜀). `tests/wetax_stale_result.test.mjs`와 `tests/wetax_submit_states.test.mjs`(단계마다 무슨 일로 멈추든 이력과 안내가 맞는지 보는 표)는 헤드리스 Chrome의 가짜 위택스 화면(`tests/fake_wetax.mjs`)에서 돈다.
