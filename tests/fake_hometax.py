"""시험용 가짜 홈택스 파일변환신고 화면(가상 자료만). 인터넷에 나가지 않는다.

2026-12-24 가상 상속세 두 건을 올려 받은 실제 화면 글의 짜임을 옮겼다: 본문에 1초마다 줄어드는 로그인 남은 시간이 있고,
올리기 칸과 「검증결과내역」에 각각 파일 이름이 있으며, 결과에 라인(줄)수·오류 수가 나온다. 앞 검증의 결과가 언제
그려지는지, 서버가 무엇을 돌려주는지는 시험마다 CONFIG로 정한다. 검증 결과는 이 PC 안의 작은 서버에 물어 받는다(answer).
"""
from __future__ import annotations

import json
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HTML = """<!doctype html><html lang="ko"><meta charset="utf-8"><body>
<div id="clock">29:59시간연장</div>
<div>[파일선택] → [파일검증하기] → 비밀번호 입력 → 이동 → 검증결과내역 확인 후 [제출하러 가기]</div>
<div id="convert"><div>변환파일선택</div><input type="file" id="file"><div id="slot"></div>
<div>검증결과내역</div><div id="pane"></div><div id="state"></div>
<input type="button" id="verify" value="파일검증하기"><a href="#" id="go">제출하러 가기</a></div>
<div id="list" style="display:none"></div>
<script>
const C = CONFIG;
window.hits = [];
const $ = id => document.getElementById(id);
let left = 1799, shown = null;
setInterval(() => { left--; $('clock').innerText = Math.floor(left/60) + ':' + (left%60) + '시간연장'; }, C.tick);
const answer = (ms, then) => fetch('/answer?ms=' + ms).then(then);   // 서버가 ms 뒤에 답한다
function paint(r) {   // 검증결과내역과 상태 줄을 그린다
  shown = r;
  const cells = ['형식검증','대상 납세자수',1,'- 라인(줄)수',r.lines,'오류 납세자수',r.bad?1:0,'- 오류항목수',r.bad||0,
    '내용검증대상 납세자수',r.bad?0:1,'내용검증','오류납세자수(확인납세자수)',0,'- 오류항목수',0,'정상납세자수',r.bad?0:1];
  $('pane').innerText = [r.name, ...cells].join('\\n');
  $('state').innerText = r.bad ? '[형식검증하기]가 완료 되었습니다.\\n내용검증이 가능한 자료가 존재하지 않습니다. 오류내용 확인 후 다시 변환하세요.'
                               : '[내용검증하기]가 완료 되었습니다.';
}
if (C.stuck) answer(8000, () => 0);
if (C.old) { if (C.oldAt) answer(C.oldAt, () => paint(C.old)); else paint(C.old); }
$('file').onchange = e => { const f = e.target.files[0]; window.uploaded = f.name; $('slot').innerText = f.name + ' ( 9,136 Byte )'; };
$('verify').onclick = () => {
  window.hits.push('verify');
  const mine = Object.assign({name: window.uploaded, lines: C.lines, bad: 0}, C.mine || {});
  if (C.renameEarly) $('pane').innerText = $('pane').innerText.replace(shown.name, window.uploaded);
  if (C.progress) setTimeout(() => { $('state').innerText = '[형식검증하기]가 진행중입니다. 파일 크기에 따라'; }, C.progressAt || 30);
  if (C.oldAfterClick) setTimeout(() => paint(C.oldAfterClick), C.oldAfterClickAt);
  if (!C.never) answer(C.doneAt, () => paint(mine));
};
function popup(then) {   // 화면 안 알림(WebSquare confirm)의 짜임
  const box = document.createElement('div'); box.id = 'p1_wframe'; box.innerText = '정상 변환된 신고서를 제출합니다';
  const ok = document.createElement('input'); ok.type = 'button'; ok.id = 'p1_wframe_btn_confirm'; ok.value = '확인';
  ok.onclick = () => { box.remove(); window.hits.push('confirmed'); if (then) then(); };
  box.appendChild(ok); document.body.appendChild(box);
}
function draw(rows, total) {
  $('list').innerText = '[전자파일 제출하기] 버튼 누른 후 접수증을 꼭 확인하셔야 합니다.\\n' + rows.map((r, i) =>
    [i+1,'상호(성명)',r.name,'사업자(주민) 등록번호',r.id,'과세년월',r.period||'2026년1월','신고구분',r.kind||'정기','신고서종류',r.form,
     '신고유형',r.type||'정기신고','접수여부',r.status||'미제출(2종)','과세표준',r.base,'실제납부할세액(본세)','50,000'].join('\\n\\n')).join('\\n')
    + '\\n1\\n다음\\n총' + (total || C.total || rows.length) + '건';
}
$('go').onclick = () => {
  window.hits.push('go'); $('convert').style.display = 'none'; $('list').style.display = '';
  if (C.rowsFirst) { draw(C.rowsFirst); setTimeout(() => draw(C.rows), C.rowsAt); } else draw(C.rows);
  const b = document.createElement('input'); b.type = 'button'; b.value = '전자파일 제출하기';
  b.onclick = () => window.hits.push('SUBMIT'); document.body.appendChild(b);
};
</script></body></html>"""

DEFAULT = {"tick": 100, "lines": 0, "doneAt": 400, "progress": True, "rows": []}


def html(**config) -> str:
    return HTML.replace("CONFIG", json.dumps(DEFAULT | config, ensure_ascii=False), 1)


@contextmanager
def server():
    """html()의 화면과 늦게 오는 답을 주는 이 PC 안의 서버. 쓰는 쪽은 .page에 화면을 넣고 .url을 연다."""
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            text = "{}"
            if self.path.startswith("/answer"):
                threading.Event().wait(int(self.path.split("ms=")[1]) / 1000)  # time.sleep은 시험이 줄여 놓는다
            elif self.path == "/":
                text = self.server.page
            data = text.encode()
            try:
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            except OSError:
                pass  # 화면이 먼저 닫혔다

        def log_message(self, *args):
            pass

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    httpd.daemon_threads = True
    httpd.page, httpd.url = "", f"http://127.0.0.1:{httpd.server_port}/"
    threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
    try:
        yield httpd
    finally:
        httpd.shutdown()


def body(name: str = "", lines: int = 5, *, bad: int = 0, state: str | None = None, clock: str = "29:59", slot: str = "") -> str:
    """화면 본문 글(가짜 Page용). name이 없으면 결과 칸이 비어 있다. state: done(이름이 있을 때 기본) | fail | progress | ""(표시 없음)."""
    state = ("done" if name else "") if state is None else state
    pane = (f"{name}\n형식검증\n대상 납세자수\n1\n- 라인(줄)수\n{lines}\n오류 납세자수\n{1 if bad else 0}\n- 오류항목수\n{bad}\n"
            "내용검증대상 납세자수\n1\n내용검증\n오류납세자수(확인납세자수)\n0\n- 오류항목수\n0\n정상납세자수\n1\n") if name else ""
    status = {"done": "[내용검증하기]가 완료 되었습니다.", "progress": "[형식검증하기]가 진행중입니다. 파일 크기에 따라", "": "",
              "fail": "[형식검증하기]가 완료 되었습니다.\n내용검증이 가능한 자료가 존재하지 않습니다."}[state]
    return f"{clock}시간연장\n→ 검증결과내역 확인 후 [제출하러 가기]\n변환파일선택\n{slot}\n검증결과내역\n{pane}{status}\n"


def _text(value: str, size: int) -> bytes:
    return value.encode("cp949").ljust(size)


def filing(folder: Path, tax: str, name: str = "가상갑", tax_base: int = 10_000_000, rrn: str = "9001011000027",
           lines: int = 5, file_name: str = "", heir: str = "가상상속", heir_rrn: str = "8002021000013",
           detail: str = "01", period: str = "202601", kind: str = "03") -> Path:
    """세목별 신고 파일 모양(가상값). 상속세의 name은 피상속인, heir는 신고인이다. lines는 전체 줄 수.
    detail은 신고구분상세코드(01 정기·02 수정·03 기한후), period는 과세기간 년월, kind는 양도세의 01 확정·03 예정이다."""
    form = {"양도소득세": b"C116300", "증여세": b"G101500", "상속세": b"G101000"}[tax]
    ident = heir_rrn if tax == "상속세" else rrn
    if tax == "양도소득세":
        codes = f"0122{kind}1{period}{detail}D{kind}"
    else:
        codes = f"3301{detail}{'D21' if tax == '증여세' else 'D11'}1{period}"
    head = bytearray(b"01" + form + ident.encode() + codes.encode() + b" " * 200)
    records = [head]
    base_at = {"양도소득세": (51, 64), "증여세": (178, 191), "상속세": (51, 65)}[tax]
    if tax == "양도소득세":
        head[71:101] = _text(name, 30)
        amount = bytearray(b"03" + form + b"Z00" + b"0" * 440)
    else:
        if tax == "증여세":
            person = b"02" + form + rrn.encode() + _text(name, 30)
        else:  # 양도석사 inheritance_filing L02: 신고인 성명 10~39·번호 40~52, 피상속인 성명 210~239·번호 240~252
            person = b"02" + form + _text(heir, 30) + heir_rrn.encode() + b" " * 157 + _text(name, 30) + rrn.encode()
        records.append(bytearray(person))
        amount = bytearray(b"03" + form + b"0" * 691)
    sign = "-" if tax_base < 0 else ""
    width = base_at[1] - base_at[0]
    amount[base_at[0]:base_at[1]] = (sign + str(abs(tax_base)).rjust(width - len(sign), "0")).encode()
    records.append(amount)
    records += [b"05" + form] * (lines - len(records))
    path = folder / (file_name or f"20261224{form.decode()}.01")
    path.write_bytes(b"\r\n".join(bytes(r) for r in records) + b"\r\n")
    return path
