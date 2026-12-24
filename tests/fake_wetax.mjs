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
const uploadPage = `${HEAD}<input type="file" id="file"><a href="#" onclick="location.href='${VALIDATION_PATH}'">다음</a></body></html>`;
const resultPage = `${HEAD}<div>양도소득분 회계파일신고 결과</div></body></html>`;
const validationPage = config => `${HEAD}<div id="titleMsg">검증 중입니다.</div><div id="div_errList" style="display:none">오류자료</div>
<table id="tbl_dclrList"><tbody></tbody></table><button id="btnSend" onclick="window.sent = true">제출</button>
<script>
const C = ${JSON.stringify(config)};
const $ = id => document.getElementById(id);
window.paint = r => {
  $('titleMsg').innerText = r.title || ${JSON.stringify(PASSED)};
  $('div_errList').style.display = r.title ? '' : 'none';
  document.querySelector('#tbl_dclrList tbody').innerHTML = (r.title ? [] : r.rows)
    .map(cells => '<tr>' + cells.map(c => '<td>' + c + '</td>').join('') + '</tr>').join('');
};
if (C.old) paint(C.old);
if (C.stuck) fetch('/answer?ms=60000');
if (C.mine) fetch('/answer?ms=' + (C.doneAt || 0)).then(() => paint(C.mine));
</script></body></html>`;

export async function launch() {
  try {
    // 이름 풀이를 모두 막는다. 가짜 답(route)이 빠져도 위택스에 닿지 않는다.
    return await chromium.launch({ channel: "chrome", headless: true, args: ["--host-resolver-rules=MAP * ~NOTFOUND"] });
  } catch {
    return null;  // Chrome이 없는 곳. 시험은 건너뛴다
  }
}

/** 가짜 화면을 붙인 실행 한 벌. screen은 validationPage의 config, hooks.approve는 사용자 확인 창을 대신한다. */
export async function setup(t, browser, dir, screen, { approve = async () => true, ...changes } = {}) {
  const context = await browser.newContext();
  t.after(() => context.close());
  await context.route("**/*", async route => {
    const url = new URL(route.request().url());
    const html = { [new URL(UPLOAD_URL).pathname]: uploadPage, [RESULT_PATH]: resultPage,
      [VALIDATION_PATH]: validationPage(screen) }[url.pathname];
    if (url.origin !== ORIGIN) return route.abort();
    if (url.pathname === "/answer") {
      await new Promise(resolve => setTimeout(resolve, Number(url.searchParams.get("ms"))).unref());
      return route.fulfill({ body: "{}" }).catch(() => {});  // 화면이 먼저 닫혔다
    }
    return html ? route.fulfill({ contentType: "text/html; charset=utf-8", body: html }) : route.abort();
  });
  const raw = await context.newPage();
  const page = new ChromePage(raw);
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
  return { raw, page, config, driver, lines, asked, emit: line => lines.push(line),
    path: () => new URL(raw.url()).pathname, sent: () => raw.evaluate(() => !!window.sent) };
}
