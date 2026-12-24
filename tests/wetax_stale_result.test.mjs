// 앞 검증의 결과나 다른 건의 신고 목록을 방금 올린 파일의 것으로 보지 않는지, 실제 Chrome(헤드리스 한 개)의 가짜 위택스
// 화면에서 run() 전체 흐름으로 본다(2026-12-24, 홈택스 PR 17과 같은 문제). Chrome이 없으면 건너뛴다.
import test, { after, before } from "node:test";
import assert from "node:assert/strict";
import { mkdtemp, readFile, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { run } from "../wetax/runtime.mjs";
import { UPLOAD_URL, VALIDATION_PATH } from "../wetax/workflow.mjs";
import { FAILED, launch, row, setup } from "./fake_wetax.mjs";

const UPLOAD_PATH = new URL(UPLOAD_URL).pathname;
let browser;
before(async () => { browser = await launch(); });
after(async () => { await browser?.close(); });

// during이 있으면 실행과 함께 돌린다. hang 안에 끝나지 않으면 매달린 것으로 본다.
async function go(t, screen, changes = {}, during = null, hang = 60000) {
  if (!browser) { t.skip("Chrome 없음"); return null; }
  const dir = await mkdtemp(join(tmpdir(), "wetax-stale-"));
  t.after(() => rm(dir, { recursive: true, force: true }));
  const fake = await setup(t, browser, dir, screen, changes);
  const running = run(fake.config, fake.emit, fake.driver);
  if (during) await during(fake);
  let timer;
  const hung = new Promise((_, reject) => { timer = setTimeout(() => reject(new Error("멈추지 않고 매달려 있음")), hang); });
  try { await Promise.race([running, hung]); } finally { clearTimeout(timer); }
  fake.state = JSON.parse(await readFile(fake.config.state_file, "utf8").catch(() => "{}"));
  fake.error = fake.lines.find(line => line.startsWith("ERROR ")) ?? "";
  fake.result = JSON.parse(fake.lines.find(line => line.startsWith("RESULT "))?.slice(7) ?? "null");
  return fake;
}
const until = async check => { while (!(await check())) await new Promise(r => setTimeout(r, 20)); };

function stopped(fake, pattern) {
  assert.match(fake.error, pattern);
  assert.equal(fake.result, null);
  assert.notEqual(fake.state.status, "validated");  // 멈춘 검증의 목록을 제출 단계가 쓰지 못한다
  assert.equal(fake.path(), UPLOAD_PATH);  // 다른 건의 목록과 제출 단추를 남겨 두지 않는다
}

test("정상 신고는 검증만 하기를 통과하고 대조 결과를 보인다", async t => {
  const fake = await go(t, { mine: { rows: [row()] } });
  if (!fake) return;
  assert.equal(fake.error, "");
  assert.equal(fake.result.rows[0].name, "가상인");
  assert.equal(fake.lines.filter(line => line.startsWith("대조 ") && line.endsWith("같음")).length, 3);
  assert.equal(fake.path(), VALIDATION_PATH);
  assert.equal(await fake.sent(), false);
});

for (const [what, changes, pattern] of [
  ["성명", { name: "가상타인" }, /가상타인/], ["납부예정금액", { amount: "2,000" }, /납부예정금액/],
  ["귀속연도", { year: "2025" }, /귀속연도/], ["가려진 성명", { name: "가*인" }, /성명/],
]) {
  test(`검증만 하기도 화면의 「${what}」 칸이 신고 파일과 다르거나 확인되지 않으면 멈춘다`, async t => {
    const fake = await go(t, { mine: { rows: [row(changes)] } });
    if (fake) stopped(fake, pattern);
  });
}

test("먼저 보인 다른 건의 결과가 아니라 늦게 온 우리 결과를 쓴다", async t => {
  const fake = await go(t, { old: { rows: [row({ name: "가상타인" })] }, mine: { rows: [row()] }, doneAt: 900 });
  if (!fake) return;
  assert.equal(fake.error, "");
  assert.equal(fake.result.rows[0].name, "가상인");
});

test("성명과 금액까지 같은 앞 결과가 먼저 보여도 우리 파일의 오류를 놓치지 않는다", async t => {
  const fake = await go(t, { old: { rows: [row()] }, mine: { title: FAILED }, doneAt: 900 });
  if (!fake) return;
  assert.match(fake.error, /서식검증 오류/);
  assert.equal(fake.result, null);
  assert.equal(fake.path(), VALIDATION_PATH);  // 오류자료는 사용자가 보도록 화면에 남긴다
});

test("앞 건의 오류가 먼저 보여도 우리 결과를 기다린다", async t => {
  const fake = await go(t, { old: { title: FAILED }, mine: { rows: [row()] }, doneAt: 900 });
  if (fake) assert.equal(fake.error, "");
});

test("새 결과가 오지 않고 다른 건의 결과만 남아 있으면 멈춘다", async t => {
  const fake = await go(t, { old: { rows: [row({ name: "가상타인" })] } });
  if (fake) stopped(fake, /가상타인/);
});

test("답을 기다리는 요청이 끝나지 않으면 지금 보이는 결과를 우리 것으로 보지 않는다", async t => {
  const fake = await go(t, { old: { rows: [row()] }, stuck: true }, { settle_wait_ms: 800 });
  if (fake) stopped(fake, /확인하지 못/);
});

test("자동 제출도 다른 건이면 확인 창을 묻기 전에 멈춘다", async t => {
  const fake = await go(t, { mine: { rows: [row({ name: "가상타인" })] } }, { action: "run", auto_submit: true });
  if (!fake) return;
  stopped(fake, /가상타인/);
  assert.deepEqual(fake.asked, []);
  assert.equal(fake.state.history?.[fake.config.sha256], undefined);
});

test("확인 창이 떠 있는 동안 목록이 바뀌면 제출 단추를 누르지 않는다", async t => {
  const approve = async raw => { await raw.evaluate(cells => window.paint({ rows: [cells] }), row({ name: "가상타인" })); return true; };
  const fake = await go(t, { mine: { rows: [row()] } }, { action: "run", auto_submit: true, approve });
  if (!fake) return;
  assert.equal(fake.asked.length, 1);
  assert.match(fake.error, /변경|다릅니다/);
  assert(!fake.lines.includes("STEP 제출"));
  assert.equal(fake.page.submitApproved, false);
  assert.equal(fake.path(), UPLOAD_PATH);
  assert.equal(fake.state.history?.[fake.config.sha256], undefined);
});

test("사용자 제출을 기다리는 동안 다른 건의 목록으로 바뀌면 알리고 멈추며 이력을 지우지 않는다", async t => {
  const fake = await go(t, { mine: { rows: [row()] } }, { action: "run", user_submit_wait_ms: 20000 }, async f => {
    await until(() => f.lines.some(line => line.startsWith("STEP 제출 대기") || line.startsWith("ERROR ")));
    await f.raw.evaluate(cells => window.paint({ rows: [cells] }), row({ name: "가상타인" }));
  });
  if (!fake) return;
  assert(fake.lines.some(line => line.startsWith("대조 제출 목록") && line.includes("다름")));
  assert.match(fake.error, /제출 여부를 모릅니다/);
  assert.equal(fake.path(), UPLOAD_PATH);
  assert.equal(fake.state.history[fake.config.sha256].status, "submitting");
});

// ---- 독립 검토(2026-12-24)의 재현. 괄호는 검토 보고서의 번호다 ----

const PAINT = `const OUR = ${JSON.stringify({ rows: [row()] })}, OTHER = ${JSON.stringify({ rows: [row({ name: "가상타인", amount: "9,000" })] })},
  BAD = ${JSON.stringify({ title: FAILED })};`;
const REAL = { settle_ms: 1500, settle_poll_ms: 250, settle_wait_ms: 10000 };  // 실제 설정의 기다림
const AUTO = { action: "run", auto_submit: true };
const refresh = async raw => { await raw.evaluate(() => window.refresh()); return true; };
const COVER = `const cover = document.createElement('div'); cover.style = 'position:fixed;inset:0;background:#fff8'; document.body.append(cover);`;

for (const [name, move] of [
  ["replaceState", "setTimeout(() => history.replaceState(null, '', location.href), 200);"],
  ["#만 바뀜", "setTimeout(() => { location.hash = 'list'; }, 200);"], ["주소가 그대로", ""],
]) {
  test(`답을 기다리는 중 같은 화면 안에서 주소가 바뀌어도 기다리던 요청을 잊지 않는다: ${name}(a3·a3b)`, async t => {
    const fake = await go(t, { script: `${PAINT} paint(OUR); answer(4000).then(() => paint(BAD)); ${move}` }, REAL);
    if (!fake) return;
    assert.match(fake.error, /서식검증 오류/);
    assert.equal(fake.result, null);
  });
}

test("떠난 업로드 화면의 끝나지 않은 요청은 새 화면에서 세지 않는다", async t => {
  const fake = await go(t, { mine: { rows: [row()] }, leftover: true });
  if (fake) assert.equal(fake.error, "");
});

test("자동 제출은 대조한 우리 건을 한 번만 낸다", async t => {
  const fake = await go(t, { mine: { rows: [row()] } }, AUTO);
  if (!fake) return;
  assert.equal(fake.error, "");
  assert.equal(fake.received.length, 1);
  assert.match(fake.received[0], /가상인/);
  assert.equal(fake.state.history[fake.config.sha256].status, "submitted");
});

test("확인 창이 떠 있는 동안 시작된 요청이 끝나며 다른 사람 목록이 되면 누르기 전에 멈춘다(b1)", async t => {
  const fake = await go(t, { script: `${PAINT} paint(OUR); window.refresh = () => { ${COVER}
    answer(1500).then(() => { paint(OTHER); cover.remove(); }); };` }, { ...AUTO, approve: refresh });
  if (!fake) return;
  assert.deepEqual(fake.received, []);
  assert.match(fake.error, /변경되었습니다/);
  assert(!fake.lines.includes("STEP 제출"));
  assert.equal(fake.state.history?.[fake.config.sha256], undefined);  // 누르는 단계 앞이라 다시 진행할 수 있다
  assert.equal(fake.path(), UPLOAD_PATH);
});

// 확인 창 동안 단추를 누를 수 없게 해 두고, 마지막 대조가 끝나 누르려고 기다리는 때에 화면을 바꾼다
const DISABLE = "window.refresh = () => { $('btnSend').disabled = true; };";
for (const [name, screen, pattern] of [
  ["목록이 다른 사람 것으로 바뀜", { script: `${PAINT} paint(OUR); window.refresh = () => { ${COVER}
    window.change = () => { paint(OTHER); cover.remove(); }; };` }, /누름을 막았습니다/],
  ["우리 목록에 다른 사람 건이 더해짐", { script: `${PAINT} paint(OUR); ${DISABLE}
    window.change = () => { paint({ rows: [...OUR.rows, ...OTHER.rows] }); $('btnSend').disabled = false; };` }, /누름을 막았습니다/],
  ["화면을 다시 불러와 다른 사람 건이 나옴(b2)", n => ({ script: n === 1 ?
    `${PAINT} paint(OUR); ${DISABLE} window.change = () => location.reload();` : `${PAINT} paint(OTHER);` }), /누른 것을 확인하지 못했습니다/],
  ["화면을 다시 불러와 우리 건이 나와도 대조한 화면이 아님", n => ({ script: n === 1 ?
    `${PAINT} paint(OUR); ${DISABLE} window.change = () => location.reload();` : `${PAINT} paint(OUR);` }), /누른 것을 확인하지 못했습니다/],
  ["단추가 새로 그려짐", { script: `${PAINT} paint(OUR); ${DISABLE} window.change = () => { paint(OTHER);
    const b = $('btnSend').cloneNode(true); b.disabled = false; $('btnSend').replaceWith(b); };` }, /누른 것을 확인하지 못했습니다/],
  ["단추를 끝내 누를 수 없음", { script: `${PAINT} paint(OUR); ${DISABLE} window.change = () => {};` }, /누른 것을 확인하지 못했습니다/],
]) {
  test(`자동 제출은 마지막 대조와 누름 사이에 바뀐 건을 내지 않고 「확인 필요」로 남긴다: ${name}`, async t => {
    const fake = await go(t, screen, { ...AUTO, approve: refresh, submit_click_ms: 2000 }, async f => {
      await until(() => f.lines.some(line => line === "STEP 제출" || line.startsWith("ERROR ")));
      await f.raw.evaluate(() => window.change());
    });
    if (!fake) return;
    assert.deepEqual(fake.received, []);
    assert.match(fake.error, pattern);
    assert.match(fake.error, /제출 여부를 모릅니다/);
    assert.equal(fake.result, null);
    assert.equal(fake.state.history[fake.config.sha256].status, "submitting");  // 다시 실행해도 누르지 않는다
    assert.equal(fake.path(), UPLOAD_PATH);
  });
}

const waiting = fake => until(() => fake.lines.some(line => line.startsWith("STEP 제출 대기") || line.startsWith("ERROR ")));
const pressed = async (fake, answer) => {  // 사용자가 「제출」을 누르고 확인 창에 답한다
  await waiting(fake);
  const dialog = fake.raw.waitForEvent("dialog");
  fake.raw.locator("#btnSend").click().catch(() => {});
  await (await dialog)[answer]();
};

test("사용자가 확인 창을 취소한 뒤 목록이 다른 사람 것으로 바뀌면 화면을 옮긴다(c1)", async t => {
  const fake = await go(t, { script: `${PAINT} paint(OUR);` }, { action: "run", user_submit_wait_ms: 4000 }, async f => {
    await pressed(f, "dismiss");
    await f.raw.evaluate(cells => window.paint({ rows: [cells] }), row({ name: "가상타인" }));
  });
  if (!fake) return;
  assert.match(fake.error, /달라져 멈췄습니다/);
  assert.equal(fake.path(), UPLOAD_PATH);
  assert.equal(fake.state.history[fake.config.sha256].status, "submitting");
});

test("사용자가 확인을 누른 뒤에는 목록이 바뀌어도 화면을 옮기지 않고 결과를 기다린다(c3)", async t => {
  // 요청과 요청 사이가 비어도 내는 중이다
  const fake = await go(t, { script: `${PAINT} paint(OUR); window.press = () => { if (!confirm('제출하시겠습니까?')) return;
    const who = document.querySelector('#tbl_dclrList').innerText; history.replaceState(null, '', location.href); $('titleMsg').innerText = '처리 중';
    setTimeout(() => fetch('/sent?who=' + encodeURIComponent(who)).then(() => { location.href = '/etr/lit/b0703/B070301M12.do'; }), 800); };` },
  { action: "run", user_submit_wait_ms: 8000 }, f => pressed(f, "accept"));
  if (!fake) return;
  assert.equal(fake.error, "");
  assert.equal(fake.received.length, 1);
  assert.equal(fake.state.history[fake.config.sha256].status, "submitted");
});

test("사용자가 확인을 누른 뒤 화면이 그대로여도 시간이 지났다고 「미제출」로 되돌리지 않는다", async t => {
  const fake = await go(t, { script: `${PAINT} paint(OUR); window.press = () => { if (confirm('제출하시겠습니까?')) answer(60000); };` },
    { action: "run", user_submit_wait_ms: 1500 }, f => pressed(f, "accept"));
  if (!fake) return;
  assert.match(fake.error, /제출 여부를 모릅니다/);
  assert.equal(fake.state.history[fake.config.sha256].status, "submitting");
  assert.equal(fake.path(), VALIDATION_PATH);
});

// 하나만 있으면 목록 바로 옆일 때만 목록의 것으로 본다. 화면 다른 곳의 것은 wetax_submit_states 시험이 본다.
for (const [name, html, where] of [["총 건수와 쪽 번호(d3)", "<div>총 2건 <a>1</a> <a>2</a></div>", "document.body, 'beforeend'"],
  ["총 건수만", "<p>전체 신고건수 : 12건</p>", "$('tbl_dclrList'), 'beforebegin'"],
  ["쪽 번호만", "<div><strong>1</strong><a href=\"#\">2</a></div>", "$('tbl_dclrList'), 'afterend'"]]) {
  test(`목록이 한 줄이어도 화면에 더 있다고 나오면 멈춘다: ${name}`, async t => {
    const fake = await go(t, { script: `${PAINT} paint(OUR);
      ((at, where) => at.insertAdjacentHTML(where, ${JSON.stringify(html)}))(${where});` });
    if (fake) stopped(fake, /한 건보다 많/);
  });
}

test("총 1건·쪽 번호 1과 목록 위의 단계 번호는 정상 신고를 막지 않는다", async t => {
  const fake = await go(t, { script: `${PAINT} paint(OUR); document.body.insertAdjacentHTML('beforeend', '<div>총 1건 <a>1</a></div>');
    document.body.insertAdjacentHTML('afterbegin', '<ol><li><a>1</a></li><li><a>2</a></li><li><a>3</a></li></ol>');` });
  if (fake) assert.equal(fake.error, "");
});

test("결과 뒤에 뜬 알림 창을 닫지 않아도 정한 시간에 멈춘다(e1)", async t => {
  const fake = await go(t, { script: `${PAINT} paint(OUR); setTimeout(() => alert('안내'), 100);` }, { settle_wait_ms: 2000 }, null, 10000);
  if (!fake) return;
  assert.match(fake.error, /알림 창/);
  assert.equal(fake.result, null);
});

test("결과 뒤에 뜬 알림 창을 사용자가 닫으면 이어 간다", async t => {
  const fake = await go(t, { script: `${PAINT} paint(OUR); setTimeout(() => alert('안내'), 100);` }, {}, async f => {
    await (await f.raw.waitForEvent("dialog")).accept();
  });
  if (fake) assert.equal(fake.error, "");
});
