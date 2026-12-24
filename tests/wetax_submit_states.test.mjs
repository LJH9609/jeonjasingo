// 위택스 신고가 어느 단계에서 무슨 일로 끝나든 이력과 안내가 맞는지 표로 본다(2026-12-24 PR 18 재확인). 규칙은 하나다: 파일을 올려 검증
// 화면을 연 뒤 제출됐을 수 있는 낌새가 있으면 이력을 submitting으로 남기고 「확인 필요」로 알리며, 「제출하지 않았습니다」는 낌새가
// 하나도 없을 때만 쓴다. 실제 Chrome(헤드리스 한 개)의 가짜 위택스 화면에서 돈다. WETAX_TABLE=1이면 결과를 표로 찍는다.
import test, { after, before } from "node:test";
import assert from "node:assert/strict";
import { mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { run } from "../wetax/runtime.mjs";
import { FAILED, launch, row, setup } from "./fake_wetax.mjs";

let browser;
before(async () => { browser = await launch(); });
after(async () => { await browser?.close(); });

const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
const PAINT = `const OUR = ${JSON.stringify({ rows: [row()] })}, OTHER = ${JSON.stringify({ rows: [row({ name: "가상타인", amount: "9,000" })] })},
  BAD = ${JSON.stringify({ title: FAILED })};`;
// 서버가 받은 뒤에도 목록 화면이 그대로인 「제출」
const STAY = `window.press = () => { if (confirm('제출하시겠습니까?')) fetch('/sent?who=' + encodeURIComponent($('tbl_dclrList').innerText)); };`;
const COVER = `const cover = document.createElement('div'); cover.style = 'position:fixed;inset:0;background:#fff8';
  window.cover = () => document.body.append(cover); window.uncover = () => cover.remove();`;
const USER = { action: "run", user_submit_wait_ms: 1500 };
const AUTO = { action: "run", auto_submit: true, submit_click_ms: 1500, submit_result_ms: 1500 };

/** 한 번 돌리고 {서버가 받은 수, 이력, 안내 갈래, 안내 글}을 준다. hang 안에 끝나지 않으면 「매달림」이다. */
async function go(t, script, changes = {}, during = null, hang = 9000) {
  const dir = await mkdtemp(join(tmpdir(), "wetax-states-"));
  t.after(() => rm(dir, { recursive: true, force: true }));
  const fake = await setup(t, browser, dir, { script: `${PAINT} ${script}` }, { result_wait_ms: 2500, ...changes });
  const running = run(fake.config, fake.emit, fake.driver).then(() => true);
  const event = during ? during(fake) : null;
  event?.catch(() => {});
  let timer;
  const ended = await Promise.race([running, new Promise(resolve => { timer = setTimeout(() => resolve(false), hang); })]);
  clearTimeout(timer);
  if (ended) await event;
  await sleep(50);
  const state = JSON.parse(await readFile(fake.config.state_file, "utf8").catch(() => "{}"));
  const text = fake.lines.filter(line => line.startsWith("ERROR ")).join("\n");
  const result = JSON.parse(fake.lines.find(line => line.startsWith("RESULT "))?.slice(7) ?? "null");
  const say = !ended ? "매달림" : result ? { submitted: "완료", submission_unknown: "불명", validated: "검증됨" }[result.status] :
    text.includes("제출 여부를 모릅니다") ? "확인 필요" : /제출하지 않(았|고 멈)/.test(text) ? "미제출" : "그 밖의 오류";
  return { fake, text, say, received: fake.received.length, history: state.history?.[fake.config.sha256]?.status ?? "없음" };
}

// 어디서 멈추든 지켜야 하는 것
function rule({ say, received, history, text }) {
  if (received) assert.notEqual(history, "없음", "서버가 받았는데 이력이 없음");
  assert(received <= 1, "두 번 제출됨");
  assert.equal(history, { 완료: "submitted", 불명: "submission_unknown", "확인 필요": "submitting" }[say] ?? "없음", text);
  if (say === "미제출") {
    assert.equal(received, 0, "서버가 받았는데 제출하지 않았다고 알림");
    assert.match(text, /다시 진행하기 전에 .*신고내역/);
  } else {
    assert.doesNotMatch(text, /(?<!재)제출하지 않(았|고|습)|다시 진행하세요|다시 검증하세요|직접 신고하세요/);
  }
}

const shown = fake => fake.raw.waitForFunction(() => document.querySelector("#tbl_dclrList tbody tr"));
const line = (fake, head) => (async () => {
  while (!fake.lines.some(text => text.startsWith(head) || text.startsWith("ERROR "))) await sleep(10);
})();
async function press(raw, answer) {  // 사용자가 「제출」을 누르고 확인 창에 답한다
  const dialog = raw.waitForEvent("dialog");
  raw.focus("#btnSend").then(() => raw.keyboard.press("Enter")).catch(() => {});  // 가림막이 있어도 눌린다
  const asked = await dialog;
  if (answer) await asked[answer]();
}

const EVENTS = {
  "사용자가 제출": raw => press(raw, "accept"),
  "제출 뒤 목록 그대로": raw => press(raw, "accept"),
  "확인 창을 취소": raw => press(raw, "dismiss"),
  "신고 창에서 취소": (_raw, fake) => writeFile(fake().config.cancel_file, ""),
  "목록이 바뀜": raw => raw.evaluate(cells => window.paint({ rows: [cells] }), row({ name: "가상타인" })),
  "시간 초과": async () => {},
  "창 닫힘": raw => raw.close(),
};
const list = event => `${event === "제출 뒤 목록 그대로" ? STAY : ""} paint(OUR);`;
const STAGES = {
  "검증 중": (t, event) => go(t, `${list(event)} answer(${event === "시간 초과" ? 60000 : 1200});`,
    { ...USER, settle_wait_ms: event === "시간 초과" ? 1200 : 4000 }, async f => { await shown(f); await EVENTS[event](f.raw, () => f); }),
  "안내 전": (t, event) => go(t, list(event) + (event === "시간 초과" ? "setInterval(() => { $('div_errList').innerText; paint(OUR); $('titleMsg').innerText += ' '+Date.now(); }, 40);" : ""),
    { ...USER, settle_ms: 1000, settle_wait_ms: 2000 }, async f => { await shown(f); await EVENTS[event](f.raw, () => f); }),
  "제출 대기": (t, event) => go(t, list(event), USER, async f => { await line(f, "STEP 제출 대기"); await EVENTS[event](f.raw, () => f); }),
  "자동 제출 확인 창": (t, event) => {
    let fake;
    return go(t, list(event), { ...AUTO, approve: async raw => {
      await EVENTS[event](raw, () => fake);
      if (event === "사용자가 제출") await raw.waitForURL("**/B070301M12.do");
      return event !== "시간 초과";
    } }, async f => { fake = f; });
  },
  "누르는 순간": (t, event) => go(t, `${COVER} ${list(event)}`,
    { ...AUTO, approve: async raw => { await raw.evaluate(() => window.cover()); return true; } }, async f => {
      await line(f, "STEP 제출");
      // 이때의 확인 창은 프로그램도 기다리고 있어 프로그램이 받는다
      await (event === "사용자가 제출" || event === "제출 뒤 목록 그대로" ? press(f.raw, null) : EVENTS[event](f.raw, () => f));
      if (["신고 창에서 취소", "목록이 바뀜"].includes(event)) await f.raw.evaluate(() => window.uncover());
    }),
  "결과 읽기": (t, event) => go(t, list(event), { ...USER, user_submit_wait_ms: 4000, result: { after: 700, silent: event === "시간 초과",
    ...(event === "목록이 바뀜" ? { who: row({ name: "가상타인" }).join("\t") } : {}) } }, async f => {
    await line(f, "STEP 제출 대기");
    await press(f.raw, "accept");
    await line(f, "STEP 접수 확인");
    if (["신고 창에서 취소", "창 닫힘"].includes(event)) await EVENTS[event](f.raw, () => f);
  }),
};

// [서버가 받은 수, 안내]. 이력은 안내에 따라 정해진다(rule). null은 그 단계에 있을 수 없는 일이다.
const OK = [1, "완료"], CHECK0 = [0, "확인 필요"], CHECK1 = [1, "확인 필요"], NOT = [0, "미제출"];
const EXPECTED = {
  //                    사용자가 제출, 제출 뒤 목록 그대로, 확인 창을 취소, 신고 창에서 취소, 목록이 바뀜, 시간 초과, 창 닫힘
  "검증 중":            [CHECK1, CHECK1, CHECK0, NOT, NOT, NOT, CHECK0],
  "안내 전":            [OK, CHECK1, CHECK0, NOT, NOT, NOT, CHECK0],
  "제출 대기":          [OK, CHECK1, CHECK0, NOT, CHECK0, NOT, CHECK0],
  "자동 제출 확인 창":  [CHECK1, CHECK1, CHECK0, NOT, NOT, NOT, CHECK0],
  "누르는 순간":        [OK, CHECK1, CHECK0, CHECK0, CHECK0, CHECK0, CHECK0],
  "결과 읽기":          [OK, null, null, OK, [1, "불명"], [1, "불명"], CHECK1],
};

const table = {};
test("단계마다 무슨 일로 끝나든 이력과 안내가 맞는다", { concurrency: 4 }, async t => {
  if (!browser) return t.skip("Chrome 없음");
  await Promise.all(Object.entries(EXPECTED).flatMap(([stage, cells]) => cells.map((expected, i) => {
    if (!expected) return null;
    const event = Object.keys(EVENTS)[i];
    return t.test(`${stage} · ${event}`, async t => {
      const end = await STAGES[stage](t, event);
      (table[stage] ??= {})[event] = `${end.received}건·${end.history}·${end.say}`;
      assert.deepEqual([end.received, end.say], expected, end.text);
      rule(end);
    });
  })));
});
after(() => {
  if (!process.env.WETAX_TABLE) return;
  const events = Object.keys(EVENTS);
  console.log(["단계", ...events].join(" | "));
  for (const stage of Object.keys(EXPECTED)) console.log([stage, ...events.map(event => table[stage]?.[event] ?? "-")].join(" | "));
});

const scene = (name, script, changes, during, expected, more = () => {}) => test(name, async t => {
  if (!browser) return t.skip("Chrome 없음");
  const end = await go(t, script, changes, during);
  assert.deepEqual([end.received, end.say], expected, end.text);
  rule(end);
  more(end);
});

scene("검증만 하는 사이 사용자가 제출하면 「확인 필요」로 남긴다(p5)", "paint(OUR);", { settle_ms: 1000 },
  async f => { await shown(f); await press(f.raw, "accept"); }, CHECK1);
scene("검증만 하는 사이 확인 창을 취소했어도 「검증됨」으로 끝내지 않는다", "paint(OUR);", { settle_ms: 700 },
  async f => { await shown(f); await press(f.raw, "dismiss"); }, CHECK0);
scene("자동 제출 확인 창 동안 사용자가 내고 「아니요」를 눌러도 「확인 필요」로 남긴다", "paint(OUR);",
  { ...AUTO, approve: async raw => { await press(raw, "accept"); await raw.waitForURL("**/B070301M12.do"); return false; } }, null, CHECK1);
scene("안내 전에 사용자가 낸 목록이 신고 파일과 다르면 다른 신고를 냈을 수 있다고 알린다", "paint(OTHER);", { ...USER, settle_ms: 1000 },
  async f => { await shown(f); await press(f.raw, "accept"); }, CHECK1, end => assert.match(end.text, /가상타인/));
scene("서식검증 오류는 제출하지 않은 것으로 끝낸다", "paint(BAD);", USER, null, NOT, end => assert.match(end.text, /서식검증 오류/));
scene("확인을 누른 뒤 위택스가 알림으로 거절하면 그 글을 알리고 「확인 필요」로 남긴다(g3)",
  "paint(OUR); window.press = () => { if (confirm('제출하시겠습니까?')) alert('일시적인 오류입니다'); };", AUTO, null, CHECK0,
  end => assert.match(end.text, /일시적인 오류입니다/));

// ---- 목록의 것이 아닌 「총 N건」·숫자 2로 멈추지 않는다 ----
const NEWS = "document.body.insertAdjacentHTML('afterbegin', '<div>새 소식 총 3건</div>');";
const CALENDAR = "document.body.insertAdjacentHTML('beforeend', '<div class=cal><a>1</a><a>2</a><a>3</a></div>');";
for (const [name, script] of [["새 소식 칸(t1)", NEWS], ["달력(t2)", CALENDAR]]) {
  scene(`제출을 기다리는 동안 화면 다른 곳에 ${name}이 열려도 그대로 기다린다`, "paint(OUR);", { ...USER, user_submit_wait_ms: 3000 }, async f => {
    await line(f, "STEP 제출 대기");
    await f.raw.evaluate(script);
    await sleep(500);
    await press(f.raw, "accept");
  }, OK, end => assert(!end.fake.lines.some(text => text.startsWith("대조 제출 목록"))));
  scene(`자동 제출도 누르기 앞에 ${name}이 열린 것으로 멈추지 않는다`, "paint(OUR);",
    { ...AUTO, approve: async raw => { await raw.evaluate(script); return true; } }, null, OK);
}
scene("늘 보이는 「총 5건」이 목록의 것인지 정할 수 없으면 멈추지 않고 까닭을 알린다(t3)",
  "paint(OUR); document.body.insertAdjacentHTML('afterbegin', '<div>전체 레코드 총 5건</div>');", {}, null, [0, "검증됨"],
  end => assert(end.fake.lines.some(text => /^대조 신고 건수: .*총 5건.*확인 못 함/.test(text))));
test("목록의 것인지 정할 수 없는 건수는 자동 제출의 사용자 확인 창에도 보인다", async t => {
  if (!browser) return t.skip("Chrome 없음");
  const { fake, say } = await go(t, `paint(OUR); ${NEWS}`, { ...AUTO, approve: async () => false });
  assert.equal(say, "미제출");
  assert(fake.asked[0].some(text => text.includes("총 3건")));
});

// ---- 「다음」이 다른 주소를 거쳐 가도 제출로 보지 않는다. 검증 화면에 온 뒤의 요청은 그대로 제출로 본다(재확인 F12) ----
const VIA = { via: "/etr/lit/b0703/verify.do" };
const submitAfterNotice = async f => { await line(f, "STEP 제출 대기"); await press(f.raw, "accept"); };
scene("「다음」이 다른 주소로 POST한 뒤 검증 화면으로 가도 사용자 제출을 끝까지 읽는다", "paint(OUR);", { ...USER, ...VIA }, submitAfterNotice, OK);
scene("「다음」이 다른 주소를 거쳐도 자동 제출이 끝까지 간다", "paint(OUR);", { ...AUTO, ...VIA }, null, OK);
scene("「다음」이 다른 주소를 거쳐도 「검증만」이 끝난다", "paint(OUR);", VIA, null, [0, "검증됨"]);
for (const [name, changes] of [["", {}], ["(다른 주소를 거쳐 온 뒤)", VIA]]) {
  scene(`검증 화면에서 묻지 않고 다른 주소로 보낸 요청은 화면이 그대로여도 제출로 본다${name}`,
    `paint(OUR); document.body.insertAdjacentHTML('beforeend', '<form id="other" method="post" action="/sent?stay=1&who=OUR"></form>');`,
    { ...USER, ...changes }, async f => { await line(f, "STEP 제출 대기"); await f.raw.evaluate(() => document.querySelector("#other").submit()); }, CHECK1);
}

// ---- 제출과 상관없는 확인 창(로그인 연장)은 제출한 것으로 보지 않는다(F3·F6) ----
const extend = async raw => {
  const dialog = raw.waitForEvent("dialog");
  await raw.evaluate(() => { setTimeout(() => confirm("로그인 시간을 연장하시겠습니까?"), 0); });
  await (await dialog).accept();
};
scene("검증을 확인하는 동안 로그인 연장 창에 「확인」을 눌러도 이어서 제출한다(F3)", "paint(OUR);", { ...USER, settle_ms: 1000 },
  async f => { await shown(f); await extend(f.raw); await submitAfterNotice(f); }, OK);
scene("로그인 연장 창에 「확인」을 누른 뒤 목록이 바뀌어도 누르지 말라고 알린다(F6)", "paint(OUR);", USER,
  async f => { await line(f, "STEP 제출 대기"); await extend(f.raw); await EVENTS["목록이 바뀜"](f.raw); }, CHECK0,
  end => assert(end.fake.lines.some(text => /^대조 제출 목록: .*다름.*누르지 마세요/.test(text))));
scene("「제출」을 누른 뒤 뜬 창은 글이 달라도 제출로 본다",
  "paint(OUR); window.press = () => { if (confirm('계속할까요?')) fetch('/sent?who=OUR').then(() => { location.href = '/etr/lit/b0703/B070301M12.do'; }); };",
  { settle_ms: 1000 }, async f => { await shown(f); await press(f.raw, "accept"); }, CHECK1);

// ---- 안내 전에 여러 번 누르면 「확인」을 받은 때의 목록으로 견준다(C4·C5) ----
scene("안내 전에 취소한 뒤 바뀐 다른 사람의 목록을 내면 그 성명을 알린다(C4)", "paint(OUR);", { ...USER, settle_ms: 1000 },
  async f => { await shown(f); await press(f.raw, "dismiss"); await f.raw.evaluate(() => window.paint(OTHER)); await press(f.raw, "accept"); }, CHECK1,
  end => assert.match(end.text, /가상타인/));
scene("안내 전에 다른 목록을 취소하고 우리 것을 내면 끝까지 읽는다(C5)", "paint(OTHER);", { ...USER, settle_ms: 1000 },
  async f => { await shown(f); await press(f.raw, "dismiss"); await f.raw.evaluate(() => window.paint(OUR)); await press(f.raw, "accept"); }, OK);

scene("새 탭에서 검증 화면을 열어 따로 제출하면 「제출하지 않았습니다」라고 하지 않는다(N1)", "paint(OUR);", USER, async f => {
  await line(f, "STEP 제출 대기");
  const tab = await f.raw.context().newPage();
  await tab.goto(f.raw.url());
  await press(tab, "accept");
}, CHECK1);

for (const [name, changes] of [["사용자 제출", USER], ["자동 제출", AUTO]]) {
  test(`대조하는 짧은 틈에 확인 창이 떠 있어도 「취소」가 듣는다(H2): ${name}`, async t => {
    if (!browser) return t.skip("Chrome 없음");
    const end = await go(t, "paint(OUR);", changes, async f => {
      const read = f.page.evaluate.bind(f.page);
      const opened = new Promise(resolve => {
        let done = false;
        f.page.evaluate = async (...args) => {
          if (!done && f.lines.some(text => text.startsWith("검증 확인"))) {
            done = true;
            const dialog = f.raw.waitForEvent("dialog");
            f.raw.focus("#btnSend").then(() => f.raw.keyboard.press("Enter")).catch(() => {});
            resolve(await dialog);
          }
          return read(...args);
        };
      });
      await opened;  // 답하지 않고 둔다
      await writeFile(f.config.cancel_file, "");
    }, 4000);
    assert.deepEqual([end.received, end.say], CHECK0, end.text);
    rule(end);
  });
}
