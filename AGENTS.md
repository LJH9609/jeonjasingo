# 전자신고

양도석사가 만든 신고 파일(.01·.Y13)을 홈택스·위택스에 제출하는 프로그램이다. 2026-10-27 양도석사에서 분리했다. 신고 파일을 만들거나 고치는 일은 양도석사 저장소(`..\양도석사`) 몫이며 이 저장소는 양도석사 코드를 import하지 않는다.

## 구조

```text
전자신고/
├── 전자신고.cmd · run.pyw         → 실행(더블클릭, 둘 중 아무거나)
├── main.py · setup.ps1             → 진입점(양도석사가 인수와 함께 실행)·최초 준비
├── submit_ui/                      → 시작 창과 홈택스·위택스·일괄 신고 창(PySide6, .venv)
├── hometax/                        → 홈택스 브라우저 조작·스캔 나누기(시스템 Python + Playwright·pymupdf). hometax/AGENTS.md
├── wetax/                          → 위택스 브라우저 조작(Python + Node). Ego Lite 검증·Chrome 제출
├── tests/                          → 가상 자료 검사(pytest, node --test)
└── docs/                           → 결정 0011·0016, 제출 검증표
```

## 반드시 지킬 사항

- 실제 제출은 되돌릴 수 없다. 에이전트가 직접 실행할 때는 제출 전에 사용자 승인을 받는다. 가상·시험 자료는 제출하지 않는다. 다른 고객의 신고내역은 조회만 하고 삭제 요청·재제출을 하지 않는다.
- 아이디·비밀번호·인증서 비밀번호는 DPAPI 암호문으로만 다룬다. 값을 출력·기록·캡처·명령 인수에 넣지 않는다. 에이전트는 평문 비밀번호 파일을 읽거나 로그인 칸에 직접 입력하지 않는다.
- `%LOCALAPPDATA%\yangdoseoksa\` 아래 저장 위치와 DPAPI 엔트로피(`yangdoseoksa-wetax` 등)는 바꾸지 않는다. 저장된 로그인과 재제출 방지 이력이 끊긴다.
- 양도석사가 쓰는 실행 인수 `main.py hometax|wetax|batch [--tax 세목] [파일...]`을 바꾸면 양도석사 `yangdoseoksa/submit_launcher.py`도 함께 바꾼다(`tests/test_main_window.py`).
- 실제 고객 신고 파일·접수증·납부서를 Git에 넣지 않는다.
- 세부 규칙은 `hometax/AGENTS.md`(홈택스 화면 알림·대기·요소 ID·실행 기록)를 따른다.

## 검증

`.\.venv\Scripts\python.exe -m pytest -q`, `.\.venv\Scripts\python.exe -m ruff check .`, `node --test tests/wetax_runtime.test.mjs tests/wetax_chrome.test.mjs`.
