# 전자신고

양도석사가 만든 신고 파일을 홈택스·위택스에 제출하고 접수증·납부서를 받는 프로그램이다. 2026-10-27 양도석사에서 분리했다(양도석사 결정 0017). 신고 파일을 만드는 일은 양도석사가 하고, 이 프로그램은 제출만 한다.

| 신고 | 파일 | 하는 일 |
|---|---|---|
| 홈택스 | 양도소득세·증여세·상속세 `.01` | 파일변환신고: 로그인 → 업로드·검증 → 제출 → 접수증·납부서 PDF → 파일명변경기로 이름 바꾸기 |
| 위택스 | 개인지방소득세 양도소득분 `.Y13` | 회계파일신고: 검증(Ego Lite) 또는 Chrome에서 검증·제출, 가상계좌가 찍힌 납부서 PDF |
| 일괄 | `.01`·`.Y13` 여러 개(+첨부서류 PDF 또는 신고서·첨부서류 스캔 하나) | (스캔 나누기 →) 위택스 제출 → 홈택스 신고(→ 첨부서류 제출) → 위택스 납부서 순서 |

## 준비 (PC마다 한 번)

```powershell
.\setup.ps1
```

- 화면용 `.venv`(PySide6)를 만들고, 실제 브라우저 조작용 시스템 Python(`py`)에 `requirements-browser.txt`(Playwright·pywin32·pywinauto, 스캔 나누기용 pymupdf·Windows OCR)를, `wetax/`에 Node 의존성을 설치한 뒤 자동 검증을 돌린다.
- 홈택스 로그인 저장: `py -m hometax.login save "<(홈택스)아이디, 비밀번호.txt>"` → DPAPI 암호문으로 저장한다. 위택스는 「위택스 신고」 창의 「자동 로그인 설정」.
- 접수증 이름 바꾸기는 같은 폴더의 `파일명변경기`(또는 환경변수 `YANGDOSEOKSA_RENAMER_DIR`)를 쓴다.

## 실행

- `전자신고.cmd`(또는 `run.pyw`) 더블클릭 → 시작 창에서 「홈택스 신고」·「위택스 신고」·「일괄 신고」.
- 신고 파일을 시작 창이나 일괄 신고 창에 끌어다 놓으면 파일 내용(01 레코드 서식코드, `.Y13`)으로 양도·증여·상속·지방소득세를 구분해 일괄 신고 목록에 넣는다. 바로 제출하지 않으며 「일괄 신고 진행」을 눌러야 제출한다. 「일괄 검증 (제출 안 함)」은 로그인·올리기·검증·미제출 목록까지만 확인한다(`py -m hometax.batch --check <파일...>`). 홈택스가 경고 확인 창(경고/안내)을 띄우면 경고 내용을 보여 주고 그 파일만 「경고 확인 필요」로 멈춘다. 그 파일의 제출은 사람이 Chrome에서 직접 한다. 빈 파일·암호화 파일(`.enc`)·모르는 확장자(`.Y11` 등)·폴더는 넣지 않고 알린다.
- 첨부서류 PDF도 일괄 신고 목록에 넣을 수 있다. 파일 이름에 신고인 성명이 있어야 한다(예: `홍길동님_첨부서류.pdf`). 프로그램은 신고 파일의 신고인 성명(양도소득세는 01 레코드, 증여세는 02 레코드 수증자)으로 짝을 찾고, 그 신고가 접수된 뒤 첨부서류를 제출한다. 짝이 없거나 여럿이면 아무것도 제출하지 않고 멈춘다. 이름에 「첨부서류」가 있어야 첨부서류로 받는다. 접수증·납부서·나눈 신고서 PDF는 넣지 않고 알린다.
- 신고서와 첨부서류를 함께 찍은 스캔 PDF(이름에 「첨부서류」가 없는 PDF)는 하나만 넣을 수 있다. 첨부서류 PDF와 함께 넣지는 못한다. 「일괄 신고 진행」을 누르면 먼저 쪽마다 위쪽 머리글을 Windows OCR로 읽어 사람별로 나누는 안을 보여 준다(`hometax.split`). 신고서는 세법 별지 서식이 이어지는 쪽이고, 그 뒤부터 다음 사람의 신고서 전까지가 첨부서류다. 돌려 찍은 가로 서식(증여세 부표1 등)은 옆 띠를 돌려 읽는다. 「확인 필요」가 있으면 직접 확인했다고 표시해야 진행하며, 쪽 범위는 고칠 수 있다. 승인하면 `이름님_신고서.pdf`·`이름님_첨부서류.pdf`를 저장 폴더(비우면 그 사람의 신고 파일 폴더)에 쓰고, 스캔 대신 첨부서류를 목록에 넣은 뒤 신고를 시작한다. 같은 이름 파일은 덮어쓰지 않는다. 쪽이 같으면 그 파일을 쓰고, 다르면 ` (2)`를 붙인다. 「일괄 검증」은 나누는 안만 보이고 쓰지 않는다. 양도소득세·증여세 스캔만 나눈다.
- 양도소득세·증여세 신고 파일에 분납할 세액이 있는데 납부서를 2장 받지 못했거나 첨부서류 제출이 실패하면 「접수됨·후속 확인 필요」로 표시한다.
- 양도석사의 신고 버튼도 이 프로그램을 연다: `main.py hometax|wetax|batch [--tax 세목] [신고파일...]`.
- 명령줄(시스템 Python, 이 폴더에서):

```powershell
py -m hometax.login login                              # 전용 Chrome 로그인
py -m hometax.conversion run <세목> <신고파일> [폴더]     # 로그인부터 접수증·파일명 변경까지
py -m hometax.conversion prepare <세목> <신고파일>        # 로그인·업로드·검증·제출 목록 요약(제출 안 함)
py -m hometax.conversion receipt <접수번호> <폴더> <세목>  # 이미 접수된 신고의 PDF만 재발급
py -m wetax.conversion prepare <신고파일.Y13> --resume-login  # Ego Lite 검증만
py -m wetax.conversion run <신고파일.Y13>                 # Chrome 검증 후 실제 제출
py -m wetax.slip <신고파일.Y13> [폴더] --wait 20          # 가상계좌가 찍힌 납부서 PDF
py -m hometax.batch <파일...> [--out 폴더] [--wait 분]     # 일괄 신고
py -m hometax.attach <세목> <신고파일> <첨부.pdf...> [--receipt 접수번호] [--check]  # 접수된 신고에 첨부서류 제출
py -m hometax.split <스캔.pdf> <신고파일.01...> [--out 폴더]   # 스캔 나누는 안(쓰지 않음)
py -m hometax.split <스캔.pdf> <신고파일.01...> [--out 폴더] --apply "이름:1-3/4-11;…" --digest <안의 sha256>  # 승인한 쪽 범위로 나누기
```

## 저장 위치

양도석사 시절 위치를 그대로 쓴다. 바꾸면 저장된 로그인·재제출 방지 이력이 끊긴다.

- `%LOCALAPPDATA%\yangdoseoksa\hometax_credentials.json`, `wetax_credentials.json`: 로그인 암호문(현재 Windows 사용자만 복호화)
- `%LOCALAPPDATA%\yangdoseoksa\hometax\`: 제출 이력(`automation.json`)·잠금·실행 기록(`logs\`)
- `%LOCALAPPDATA%\yangdoseoksa\hometax-chrome`, `wetax-chrome`, `wetax\`: 전용 Chrome 프로필·위택스 상태

## 검증

```powershell
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe -m ruff check .
node --test tests/wetax_runtime.test.mjs tests/wetax_chrome.test.mjs
```

검사는 가상 자료만 쓴다. 실제 사이트 제출·접수의 증거가 아니다. 현재 검증 상태는 [제출 검증표](docs/taxfiling-verification-20261023.md), 범위와 근거는 [홈택스 결정 0011](docs/decisions/0011-hometax-submission.md)·[위택스 결정 0016](docs/decisions/0016-wetax-transfer-submission.md)에 있다.
