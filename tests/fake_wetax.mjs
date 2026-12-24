// 시험용 가짜 위택스 회계파일신고 화면(가상 자료만). 모든 요청을 이 PC 안에서 답하고 인터넷에 나가지 않는다.
// 화면의 칸은 저장소 기록(docs/decisions/0016)에 있는 것만 둔다: #titleMsg, #div_errList, #tbl_dclrList의 여섯 칸, #btnSend.
// 결과가 언제 그려지는지는 실제 화면에서 확인하지 못했다. 앞 결과가 먼저 보이는 경우를 config로 만든다.
import { chromium } from "../wetax/node_modules/playwright-core/index.mjs";
import { createHash } from "node:crypto";
import { writeFile } from "node:fs/promises";
import { join } from "node:path";
import { ChromePage } from "../wetax/chrome.mjs";
import { UPLOAD_URL, VALIDATION_PATH, RESULT_PATH } from "../wetax/workflow.mjs";

const ORIGIN = "https://www.wetax.go.kr";
export const PASSED = "신고서식 검증이 완료되었습니다.";
export const FAILED = "신고서식 검증결과 오류가 발생했습니다.";
export const row = (changes = {}) => {
  const r = { city: "가상시", name: "가상인", year: "2026", due: "2026-11-30", amount: "1,000", ...changes };
  return ["1", r.city, r.name, r.year, r.due, r.amount];
};

const HEAD = '<!doctype html><html lang="ko"><meta charset="utf-8"><body><a href="#">로그아웃</a>';
// via를 주면 「다음」이 그 주소로 POST한 뒤 검증 화면으로 간다(실제 위택스가 그러는지는 모른다).
const uploadPage = (config, via) => `${HEAD}<input type="file" id="file"><form id="next" method="post" action="${via}"></form>
<a href="#" onclick="${via ? "document.getElementById('next').submit()" : `location.href='${VALIDATION_PATH}'`}">다음</a>
<script>if (${!!config.leftover}) fetch('/answer?ms=60000');</script></body></html>`;
// 결과 화면. after(밀리초) 뒤에 그린다. who를 주면 낸 것 대신 그 글이 나오고, silent면 완료 글이 끝내 나오지 않는다.
const resultPage = (sent, { after = 0, who = sent, silent = false } = {}) => `${HEAD}<div id="out">처리 결과</div><script>
if (!${silent}) setTimeout(() => { document.getElementById('out').innerHTML = '<div>양도소득분 회계파일신고가 정상적으로 완료되었습니다.</div><div>' +
  ${JSON.stringify(who)} + '</div>'; }, ${after});</script></body></html>`;
const validationPage = config => `${HEAD}<div id="titleMsg">검증 중입니다.</div><div id="div_errList" style="display:none">오류자료</div>
<table id="tbl_dclrList"><tbody></tbody></table><button id="btnSend" onclick="window.press()">제출</button>
<script>
const C = ${JSON.stringify(config)};
const $ = id => document.getElementById(id);
window.paint = r => {
  $('titleMsg').innerText = r.title || ${JSON.stringify(PASSED)};
  $('div_errList').style.display = r.title ? '' : 'none';
  document.querySelector('#tbl_dclrList tbody').innerHTML = (r.title ? [] : r.rows)
    .map(cells => '<tr>' + cells.map(c => '<td>' + c + '</td>').join('') + '</tr>').join('');
};
// 「제출」: 확인 창을 받으면 그때 화면에 있는 목록이 서버로 간다. 서버가 받은 것은 fake.received에 남는다.
window.press = () => {
  window.sent = true;
  const who = document.querySelector('#tbl_dclrList').innerText;
  if (confirm('제출하시겠습니까?')) fetch('/sent?who=' + encodeURIComponent(who)).then(() => { location.href = '${RESULT_PATH}'; });
};
window.answer = ms => fetch('/answer?ms=' + ms);
if (C.old) paint(C.old);
if (C.stuck) fetch('/answer?ms=60000');
if (C.mine) fetch('/answer?ms=' + (C.doneAt || 0)).then(() => paint(C.mine));
${config.script || ""}
</script></body></html>`;

export async function launch() {
  try {
    // 이름 풀이를 모두 막는다. 가짜 답(route)이 빠져도 위택스에 닿지 않는다.
    return await chromium.launch({ channel: "chrome", headless: true, args: ["--host-resolver-rules=MAP * ~NOTFOUND"] });
  } catch {
    return null;  // Chrome이 없는 곳. 시험은 건너뛴다
  }
}

/** 가짜 화면을 붙인 실행 한 벌. screen은 validationPage의 config(또는 몇 번째로 연 화면인지 받아 config를 주는 함수, script는
 *  화면에서 돌 스크립트), hooks.approve는 사용자 확인 창을 대신한다. */
export async function setup(t, browser, dir, screen, { approve = async () => true, result = {}, via = "", ...changes } = {}) {
  const context = await browser.newContext();
  t.after(() => context.close());
  const received = [];
  let opened = 0;
  const screenConfig = () => typeof screen === "function" ? screen(++opened) : screen;
  await context.route("**/*", async route => {
    const url = new URL(route.request().url());
    const html = { [new URL(UPLOAD_URL).pathname]: () => uploadPage(typeof screen === "function" ? {} : screen, via),
      [RESULT_PATH]: () => resultPage(received.at(-1) ?? "", result), [VALIDATION_PATH]: () => validationPage(screenConfig()) }[url.pathname]?.();
    if (url.origin !== ORIGIN) return route.abort();
    if (url.pathname === "/answer") {
      await new Promise(resolve => setTimeout(resolve, Number(url.searchParams.get("ms"))).unref());
      return route.fulfill({ body: "{}" }).catch(() => {});  // 화면이 먼저 닫혔다
    }
    if (url.pathname === "/sent") {
      received.push(url.searchParams.get("who"));
      // stay면 화면을 바꾸지 않는 답을 준다
      return route.fulfill(url.searchParams.has("stay") ? { status: 204 } : { body: "{}" });
    }
    if (via && url.pathname === via) {
      return route.fulfill({ contentType: "text/html; charset=utf-8", body: `<script>location.replace('${VALIDATION_PATH}')</script>` });
    }
    return html ? route.fulfill({ contentType: "text/html; charset=utf-8", body: html }) : route.abort();
  });
  const raw = await context.newPage();
  const page = new ChromePage(raw);
  await page.watchDialogs?.();
  const asked = [];
  page.approveSubmit = async (config, what, details) => {
    asked.push(details);
    page.submitApproved = await approve(raw);
    return page.submitApproved;
  };
  const filing = join(dir, "가상.Y13");
  await writeFile(filing, "synthetic-file");
  const config = { action: "prepare", filing, sha256: createHash("sha256").update("synthetic-file").digest("hex"),
    owner: "가상인", payable: 1000, year: "2026", state_file: join(dir, "state.json"), cancel_file: join(dir, "cancel"),
    settle_ms: 300, settle_poll_ms: 50, settle_wait_ms: 3000, user_submit_wait_ms: 1500, user_submit_poll_ms: 50, ...changes };
  const driver = { async connect() { return { spaceId: "fake", page: () => page, async handOff() {} }; } };
  const lines = [];
  return { raw, page, config, driver, lines, asked, received, emit: line => lines.push(line),
    path: () => new URL(raw.url()).pathname, sent: () => raw.evaluate(() => !!window.sent) };
}
