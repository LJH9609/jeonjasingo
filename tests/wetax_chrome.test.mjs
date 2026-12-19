import test from "node:test";
import assert from "node:assert/strict";
import { EventEmitter } from "node:events";
import { mkdtemp, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import {
  ChromePage,
  chromeDriver,
  classifyLoginDialog,
  HEADLESS_BLOCKED_MESSAGE,
  INSTALL_DIALOG_MESSAGE,
  launchOptions,
  PROFILE_LOCKED_MESSAGE,
} from "../wetax/chrome.mjs";

test("Chrome 어댑터는 공유 엔진의 파일 입력을 그대로 연결한다", async () => {
  const raw = new EventEmitter();
  const seen = [];
  raw.locator = selector => ({ setInputFiles: async files => seen.push([selector, files]) });
  raw.url = () => "https://www.wetax.go.kr/";
  const page = new ChromePage(raw);
  await page.setInputFiles("input[type=file]", ["C:/가상.Y13"]);
  assert.deepEqual(seen, [["input[type=file]", ["C:/가상.Y13"]]]);
  assert.equal(page.url(), "https://www.wetax.go.kr/");
});

test("Chrome 제출 확인창을 자동 승인하지 않고 공유 엔진의 확인을 기다린다", async () => {
  const raw = new EventEmitter();
  let complete;
  let accepted = false;
  raw.locator = () => ({
    evaluate: async () => ["제출", ""],
    click: () => new Promise(resolve => {
      complete = resolve;
      queueMicrotask(() => raw.emit("dialog", {
        type: () => "confirm",
        message: () => "제출하시겠습니까?",
        accept: async () => { accepted = true; complete(); },
      }));
    }),
  });
  const page = new ChromePage(raw);
  page.submitApproved = true;  // 사용자가 확인 창에서 「예」를 누른 뒤(approveSubmit)
  const receipt = await page.click("#btnSend");
  assert.equal(accepted, false);
  assert.equal(receipt.dialog.message, "제출하시겠습니까?");
  assert.equal((await page.info()).dialog.type, "confirm");
  await page.acceptDialog();
  assert.equal(accepted, true);
  assert.equal((await page.info()).dialog, null);
});

test("Chrome 일반 버튼은 새 확인창이 없어도 끝나고 임시 리스너를 남기지 않는다", async () => {
  const raw = new EventEmitter();
  raw.locator = () => ({ evaluate: async () => ["다음", ""], click: async () => {} });
  const page = new ChromePage(raw);
  assert.deepEqual(await page.click('text="다음"'), {});
  assert.equal(raw.listenerCount("dialog"), 1);
});

test("미검증 헤드리스 실행은 Chrome 연결 전에 차단한다", async () => {
  await assert.rejects(() => chromeDriver.connect({ headless: true }), new RegExp(HEADLESS_BLOCKED_MESSAGE));
});

test("Playwright persistent context 실행 옵션은 디버그 포트 없이 channel=chrome 화면 모드를 쓴다", () => {
  const opts = launchOptions();
  assert.equal(opts.channel, "chrome");
  assert.equal(opts.headless, false);
  assert.equal(opts.viewport, null);
  assert.ok(!opts.args.some(arg => arg.includes("--remote-debugging-port")));
});

test("connect는 디버그 포트 없이 launchPersistentContext로 전용 프로필을 열고 close로 정리한다", async t => {
  const dir = await mkdtemp(join(tmpdir(), "wetax-chrome-test-"));
  t.after(async () => { await rm(dir, { recursive: true, force: true }); });
  const profile = join(dir, "wetax-chrome");
  const seen = { calls: [], closed: 0 };
  const rawPage = new EventEmitter();
  rawPage.url = () => "about:blank";
  const fakeContext = new EventEmitter();
  fakeContext.pages = () => [rawPage];
  fakeContext.close = async () => { seen.closed += 1; fakeContext.emit("close"); };
  const fakeChromium = {
    async launchPersistentContext(userDataDir, options) {
      seen.calls.push({ userDataDir, options });
      return fakeContext;
    },
  };
  const task = await chromeDriver.connect({ action: "run", profile_dir: profile }, null, { chromium: fakeChromium });
  assert.equal(task.spaceId, "chrome:persistent");
  assert.equal(seen.calls.length, 1);
  assert.equal(seen.calls[0].userDataDir, profile);
  assert.equal(seen.calls[0].options.channel, "chrome");
  assert.equal(seen.calls[0].options.headless, false);
  assert.ok(!seen.calls[0].options.args.some(arg => arg.includes("remote-debugging-port")));
  await task.handOff("done");
  assert.equal(seen.closed, 0);
  await task.close();
  await task.close();
  assert.equal(seen.closed, 1);
});

test("전용 프로필이 이미 사용 중이면 알기 쉬운 한국어 안내 오류를 낸다", async t => {
  const dir = await mkdtemp(join(tmpdir(), "wetax-chrome-lock-"));
  t.after(async () => { await rm(dir, { recursive: true, force: true }); });
  const fakeChromium = {
    async launchPersistentContext() {
      throw new Error("Failed to create a ProcessSingleton for your profile directory");
    },
  };
  await assert.rejects(
    () => chromeDriver.connect({ action: "run", profile_dir: join(dir, "wetax-chrome") }, null, { chromium: fakeChromium }),
    err => err.message === PROFILE_LOCKED_MESSAGE,
  );
});

test("open 동작의 handOff는 창이 닫히거나 취소 파일이 생길 때까지 기다린다", async t => {
  const dir = await mkdtemp(join(tmpdir(), "wetax-chrome-open-"));
  t.after(async () => { await rm(dir, { recursive: true, force: true }); });
  const cancelFile = join(dir, "cancel");
  const rawPage = new EventEmitter();
  rawPage.url = () => "about:blank";
  const fakeContext = new EventEmitter();
  fakeContext.pages = () => [rawPage];
  fakeContext.close = async () => { fakeContext.emit("close"); };
  const task = await chromeDriver.connect(
    { action: "open", profile_dir: join(dir, "wetax-chrome"), cancel_file: cancelFile },
    null,
    { chromium: { launchPersistentContext: async () => fakeContext }, pollMs: 10 },
  );
  setTimeout(() => { writeFile(cancelFile, ""); }, 25);
  await task.handOff("login");
  await task.close();
});

test("로그인 대화상자 분류: 설치 안내·비밀번호 거절·일반 안내를 구분한다", () => {
  assert.equal(classifyLoginDialog("안전한 홈페이지 사용을 위해 인증서 프로그램 설치페이지로 이동합니다."), "install");
  assert.equal(classifyLoginDialog("보안프로그램 설치가 필요합니다."), "install");
  assert.equal(classifyLoginDialog("인증서 비밀번호가 틀렸습니다. (1/5)"), "rejected");
  assert.equal(classifyLoginDialog("비밀번호 오류입니다."), "rejected");
  assert.equal(classifyLoginDialog("비밀번호 오류 시 인증서가 잠깁니다."), "notice");
  assert.equal(classifyLoginDialog("키보드보안 프로그램 미사용으로 진행합니다."), "notice");
});

function createFakeHelper(behavior) {
  const sent = [];
  const child = new EventEmitter();
  child.stdout = new EventEmitter();
  child.stderr = new EventEmitter();
  child.stdin = {
    write(chunk) {
      const cmd = String(chunk).trim();
      sent.push(cmd);
      behavior.onCommand?.(cmd, child);
    },
    end() {},
  };
  child.kill = () => {};
  const spawn = () => {
    setTimeout(() => behavior.onStart?.(child), 5);
    return child;
  };
  return { spawn, sent };
}

function createFakeLoginPage(state) {
  const raw = new EventEmitter();
  raw.url = () => state.url;
  raw.goto = async url => { state.url = url; };
  raw.evaluate = async fn => {
    const src = fn.toString();
    if (src.includes("로그아웃")) return state.loggedIn;
    return null;
  };
  raw.locator = () => ({
    count: async () => 1,
    first: () => ({
      click: async () => {
        state.clicks += 1;
        if (state.onCertClick) await state.onCertClick(raw);
      },
    }),
  });
  return new ChromePage(raw);
}

test("login은 일반 안내 알림을 승인하고 네이티브 인증서 입력 후 로그인 완료를 금고에 보고한다", async () => {
  const state = { url: "https://www.wetax.go.kr/login.do", loggedIn: false, clicks: 0 };
  const dialogActions = [];
  state.onCertClick = async raw => {
    raw.emit("dialog", {
      message: () => "키보드보안 미사용 안내입니다.",
      accept: () => { dialogActions.push("accept"); },
      dismiss: () => { dialogActions.push("dismiss"); },
    });
  };
  const page = createFakeLoginPage(state);
  const { spawn, sent } = createFakeHelper({
    onStart(proc) { proc.stdout.emit("data", "READY\n"); },
    onCommand(cmd, proc) {
      if (cmd === "SIGN") {
        proc.stdout.emit("data", "SIGNED\n");
        state.loggedIn = true;
      } else if (cmd === "OK") {
        proc.emit("close", 0);
      }
    },
  });
  await chromeDriver.login(
    { python_executable: "py", repo_root: "." },
    page,
    { spawn, pollMs: 10, timeoutMs: 2000 },
  );
  assert.equal(state.clicks, 1);
  assert.deepEqual(dialogActions, ["accept"]);
  assert.deepEqual(sent, ["SIGN", "OK"]);
});

test("login은 설치 안내 알림을 승인하지 않고 닫고 즉시 안전 중단한다", async () => {
  const state = { url: "https://www.wetax.go.kr/login.do", loggedIn: false, clicks: 0 };
  const dialogActions = [];
  state.onCertClick = async raw => {
    raw.emit("dialog", {
      message: () => "안전한 홈페이지 사용을 위해 인증서 프로그램 설치페이지로 이동합니다.",
      accept: () => { dialogActions.push("accept"); },
      dismiss: () => { dialogActions.push("dismiss"); },
    });
  };
  const page = createFakeLoginPage(state);
  const { spawn, sent } = createFakeHelper({
    onStart(proc) { proc.stdout.emit("data", "READY\n"); },
    onCommand(cmd, proc) {
      if (cmd === "ABORT") proc.emit("close", 0);
    },
  });
  await assert.rejects(
    () => chromeDriver.login({ python_executable: "py", repo_root: "." }, page, { spawn, pollMs: 10, timeoutMs: 2000 }),
    err => err.message === INSTALL_DIALOG_MESSAGE,
  );
  assert.deepEqual(dialogActions, ["dismiss"]);
  assert.deepEqual(sent, ["ABORT"]);
});

test("login은 금고 잠김(4)이면 로그인 버튼을 누르기 전에 중단한다", async () => {
  const state = { url: "https://www.wetax.go.kr/login.do", loggedIn: false, clicks: 0 };
  const page = createFakeLoginPage(state);
  const { spawn } = createFakeHelper({
    onStart(proc) {
      proc.stdout.emit("data", "AUTH_BLOCKED cert\nERROR 잠금 방지 중입니다.\n");
      proc.emit("close", 4);
    },
  });
  await assert.rejects(
    () => chromeDriver.login({ python_executable: "py", repo_root: "." }, page, { spawn, pollMs: 10, timeoutMs: 2000 }),
    /잠금 방지/,
  );
  assert.equal(state.clicks, 0);
});

test("login은 UIA 0개(CrossEX Live Checker) 오류 안내를 그대로 전달한다", async () => {
  const state = { url: "https://www.wetax.go.kr/login.do", loggedIn: false, clicks: 0 };
  const page = createFakeLoginPage(state);
  const { spawn } = createFakeHelper({
    onStart(proc) { proc.stdout.emit("data", "READY\n"); },
    onCommand(cmd, proc) {
      if (cmd === "SIGN") {
        proc.stdout.emit("data", "ERROR 인증서 창(전자 서명 작성)의 UIA 자식 요소가 0개로 조회되어 CrossEX Live Checker 영향을 확인하세요.\n");
        proc.emit("close", 1);
      }
    },
  });
  await assert.rejects(
    () => chromeDriver.login({ python_executable: "py", repo_root: "." }, page, { spawn, pollMs: 10, timeoutMs: 2000 }),
    /CrossEX Live Checker/,
  );
});

test("login은 서명 뒤 비밀번호 거절 JS 알림이 뜨면 도우미에 REJECTED를 보내 금고를 잠그고 재시도하지 않는다", async () => {
  const state = { url: "https://www.wetax.go.kr/login.do", loggedIn: false, clicks: 0 };
  const dialogActions = [];
  const page = createFakeLoginPage(state);
  const { spawn, sent } = createFakeHelper({
    onStart(proc) { proc.stdout.emit("data", "READY\n"); },
    onCommand(cmd, proc) {
      if (cmd === "SIGN") {
        proc.stdout.emit("data", "SIGNED\n");
        setTimeout(() => {
          page.raw.emit("dialog", {
            message: () => "인증서 비밀번호가 틀렸습니다.",
            accept: () => { dialogActions.push("accept"); },
            dismiss: () => { dialogActions.push("dismiss"); },
          });
        }, 15);
      } else if (cmd === "REJECTED") {
        proc.emit("close", 4);
      }
    },
  });
  await assert.rejects(
    () => chromeDriver.login({ python_executable: "py", repo_root: "." }, page, { spawn, pollMs: 10, timeoutMs: 2000 }),
    /재시도하지 않습니다/,
  );
  assert.deepEqual(dialogActions, ["dismiss"]);
  assert.deepEqual(sent, ["SIGN", "REJECTED"]);
});

// --- 제출 잠금(2026-12-18): Python과 같은 판정 표(tests/fixtures/submit_guard_cases.json) ---
import { readFileSync } from "node:fs";
import { askUser, isSubmitClick, isSubmitDialog, SubmitBlocked } from "../wetax/submit_guard.mjs";

const CASES = JSON.parse(readFileSync(new URL("./fixtures/submit_guard_cases.json", import.meta.url), "utf8"));

test("제출 판정 표를 Python과 같게 본다", () => {
  for (const [label, box, blocked] of CASES.click) assert.equal(isSubmitClick(label, box), blocked, `${label} / ${box}`);
  for (const [message, blocked] of CASES.dialog) assert.equal(isSubmitDialog(message), blocked, message);
});

function lockedPage(label, onClick = () => {}) {
  const raw = new EventEmitter();
  raw.locator = () => ({
    evaluate: async () => { if (label instanceof Error) throw label; return label; },
    click: async () => { onClick(); },
  });
  return new ChromePage(raw);
}

test("사용자 확인 없이는 제출 계열 단추를 누르지 않는다", async () => {
  let clicked = 0;
  await assert.rejects(lockedPage(["제출", ""], () => clicked++).click("#btnSend"), SubmitBlocked);
  await assert.rejects(lockedPage(["확인", "신고서를 제출하시겠습니까?"], () => clicked++).click("a.ok"), SubmitBlocked);
  await assert.rejects(lockedPage(new Error("detached"), () => clicked++).click("#x"), /글자를 읽지 못해/);
  assert.equal(clicked, 0);
  const page = lockedPage(["제출", ""], () => clicked++);
  page.submitApproved = true;
  await page.click("#btnSend");
  page.endSubmit();
  await assert.rejects(page.click("#btnSend"), SubmitBlocked);
  assert.equal(clicked, 1);
});

test("사용자 확인 없이는 제출 확인창을 받지 않는다", async () => {
  const raw = new EventEmitter();
  let accepted = false;
  const page = new ChromePage(raw);
  raw.emit("dialog", { type: () => "confirm", message: () => "제출하시겠습니까?", accept: async () => { accepted = true; } });
  await assert.rejects(page.acceptDialog(), SubmitBlocked);
  assert.equal(accepted, false);
  raw.emit("dialog", { type: () => "confirm", message: () => "로그아웃 하시겠습니까?", accept: async () => { accepted = true; } });
  await page.acceptDialog();
  assert.equal(accepted, true);
});

test("확인 창의 「예」(종료 코드 0)만 허용으로 본다", async () => {
  const fake = code => () => {
    const child = new EventEmitter();
    const sent = [];
    child.stdin = { end: text => { sent.push(text); queueMicrotask(() => child.emit("close", code)); } };
    child.sent = sent;
    return child;
  };
  const config = { python_executable: "python", repo_root: "." };
  assert.equal(await askUser(config, "위택스 제출", ["가상"], { spawn: fake(0) }), true);
  assert.equal(await askUser(config, "위택스 제출", [], { spawn: fake(1) }), false);
  assert.equal(await askUser(config, "위택스 제출", [], { spawn: () => { throw new Error("no python"); } }), false);
  const page = lockedPage(["제출", ""]);
  assert.equal(await page.approveSubmit(config, "위택스 제출", [], { spawn: fake(1) }), false);
  assert.equal(page.submitApproved, false);
});
