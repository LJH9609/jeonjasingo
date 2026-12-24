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

async function go(t, screen, changes = {}, during = null) {
  if (!browser) { t.skip("Chrome 없음"); return null; }
  const dir = await mkdtemp(join(tmpdir(), "wetax-stale-"));
  t.after(() => rm(dir, { recursive: true, force: true }));
  const fake = await setup(t, browser, dir, screen, changes);
  const running = run(fake.config, fake.emit, fake.driver);
  if (during) await during(fake);
  await running;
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
