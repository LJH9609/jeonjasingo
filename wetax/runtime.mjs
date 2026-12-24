// Ego Lite의 공개 Page API로만 조작한다. 인증정보·쿠키·사이트 내부 API를 사용하지 않는다.
import { UPLOAD_URL, VALIDATION_PATH, RESULT_PATH, validationRows, assertPending, assertNotSubmitted, classifyResult, compareFiling, COMPARE_STEP } from "./workflow.mjs";
const fs = await import("node:fs/promises");
const crypto = await import("node:crypto");
const path = await import("node:path");

async function load(file) {
  try { return JSON.parse(await fs.readFile(file, "utf8")); }
  catch (error) { if (error.code === "ENOENT") return {}; throw error; }
}
async function save(file, state) {
  const temp = file + "." + crypto.randomUUID() + ".tmp";
  await fs.writeFile(temp, JSON.stringify(state), { encoding: "utf8", flag: "wx" });
  await fs.rename(temp, file);
}
async function cancelled(config) {
  try { await fs.access(config.cancel_file); }
  catch (error) { if (error.code === "ENOENT") return; throw error; }
  throw new Error("취소했습니다. 제출 이후라면 위택스 신고내역에서 접수 여부를 확인하세요.");
}
async function fileHash(config) {
  if (path.extname(config.filing).toUpperCase() !== ".Y13") throw new Error("위택스 양도소득분은 .Y13 파일을 선택하세요.");
  const bytes = await fs.readFile(config.filing);
  const digest = crypto.createHash("sha256").update(bytes).digest("hex");
  if (digest !== config.sha256) throw new Error("원본 신고 파일이 변경되었습니다. 다시 선택하고 검증하세요.");
  return digest;
}
async function view(page) {
  return page.evaluate(() => {
    const visible = e => !!e?.getClientRects().length && getComputedStyle(e).visibility !== "hidden";
    return {
      title: document.querySelector("#titleMsg")?.textContent?.trim() || "",
      submitVisible: visible(document.querySelector("#btnSend")),
      errorVisible: visible(document.querySelector("#div_errList")),
      rows: [...document.querySelectorAll("#tbl_dclrList tbody tr")].map(tr => [...tr.querySelectorAll("td")].map(td => td.textContent.trim())),
      marker: document.documentElement.dataset.yangdoseoksaValidation || "",
      upload: document.documentElement.dataset.yangdoseoksaUpload || "",
      loading: document.readyState !== "complete",
      pathname: location.pathname,
    };
  });
}
const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
const RESULT_TITLE = /완료|오류/;

// 다른 건의 신고 목록과 「제출」을 화면에 남겨 두지 않는다. 옮기지 못했으면 덧붙일 말을 돌려준다.
async function leaveList(page) {
  try { await page.goto(UPLOAD_URL); return ""; }
  catch { return " 화면을 업로드 화면으로 옮기지 못했습니다. 신고 목록이 그대로 떠 있을 수 있습니다."; }
}

// 「다음」을 누른 뒤 방금 올린 파일의 검증 결과가 다 그려지기를 기다린다. 앞 결과가 먼저 보였다가 바뀔 수 있어, 답을 기다리는
// 요청이 없고 같은 결과가 이어질 때만 쓴다(2026-12-24). 확인하지 못하면 멈춘다. Ego Lite는 요청을 셀 수 없어(검증 전용)
// 결과가 이어지는지만 본다. 화면에 파일 이름 칸이 있다는 기록이 없어 이름으로는 가르지 못한다.
const shownResult = v => JSON.stringify([v.title, v.submitVisible, v.errorVisible, v.rows]);
async function settledResult(page, config, emit, upload, before) {
  const deadline = Date.now() + (config.settle_wait_ms ?? 60000);
  let last = "", since = 0, changed = -1;
  for (;;) {
    await cancelled(config);
    const waiting = page.pendingRequests?.() ?? [];
    const current = await view(page);
    const why = waiting.length ? `답을 기다리는 요청 ${waiting.length}건(${waiting.slice(0, 3).join(", ")})` :
      current.loading ? "화면을 아직 불러오는 중" : !RESULT_TITLE.test(current.title) ? "검증이 끝나지 않음" :
      current.upload === upload && shownResult(current) === before ? "올리기 전에 있던 결과가 그대로임" : "";
    const shown = shownResult(current);
    if (shown !== last) changed++;
    if (why || shown !== last) since = Date.now();
    last = shown;
    const note = `검증 확인: 결과가 바뀐 횟수 ${changed}`;
    if (!why && Date.now() - since >= (config.settle_ms ?? 1500)) { emit(note); return current; }
    if (Date.now() >= deadline) {
      emit(`${note} · 멈춘 까닭: ${why || "결과가 계속 바뀜"}`);
      throw new Error(`위택스 검증 결과가 방금 올린 파일의 것인지 확인하지 못했습니다(${why || "결과가 계속 바뀜"}). ` +
        "제출하지 않고 멈췄습니다. 다시 진행하세요." + await leaveList(page));
    }
    await sleep(config.settle_poll_ms ?? 250);
  }
}

// 신고 파일과 목록의 한 줄을 견준다. 다르거나 확인하지 못하면 화면을 옮기고 멈춘다. show면 같아도 대조 줄을 보인다.
async function requireSameFiling(page, config, row, emit, show) {
  const { lines, stop } = compareFiling(config, row);
  if (show || stop) { emit(COMPARE_STEP); lines.forEach(line => emit(line)); }
  if (stop) throw new Error(stop + await leaveList(page));
}

// 제출 단계 바로 앞: 화면이 검증한 목록 그대로이고 신고 파일과 같은지 다시 본다.
async function requireCurrentList(page, config, state, emit, show) {
  let rows;
  try {
    const current = await view(page);
    rows = validationRows(current);
    assertPending(state, {...current, rows, sha256: await fileHash(config)});
  } catch (error) { throw new Error(error.message + await leaveList(page)); }
  await requireSameFiling(page, config, rows[0], emit, show);
  return rows;
}
async function dismissKeyboardNotice(page, config) {
  const selector = await page.evaluate(() => {
    for (const heading of document.querySelectorAll("h1,h2,h3,h4,h5,h6")) {
      if (!heading.textContent.includes("키보드보안") || !heading.getClientRects().length) continue;
      let parent = heading.parentElement;
      for (let i = 0; parent && i < 5; i++, parent = parent.parentElement) {
        const close = [...parent.querySelectorAll("a.btn-close")].find(e => e.textContent.trim() === "닫기" && e.getClientRects().length);
        if (close) { close.dataset.yangdoseoksaKeyboardClose = "true"; return '[data-yangdoseoksa-keyboard-close="true"]'; }
      }
    }
    return null;
  });
  if (selector) { await cancelled(config); await page.click(selector); }
}

export const USER_SUBMIT_WAIT_MS = 30 * 60 * 1000;

// 사용자가 제출해 결과 화면(M12)으로 넘어가기를 기다린다. 프로그램은 제출 단추·확인 창을 누르지 않는다.
// 시간이 다 되거나 취소했을 때 화면이 그대로 검증 화면(제출 단추가 보이고 확인 창이 없음)이면 누르지 않은 것으로 보고
// 이력을 되돌린다. 그 밖에는 submitting으로 남겨 자동 재제출하지 않는다.
// 되돌리기 전에 화면을 제출 단추가 없는 업로드 화면으로 옮기고, 옮겨진 것을 확인한 뒤에만 지운다. 옮기지 못하면 지우지 않는다
// (2026-12-11 검토: 되돌린 직후 남은 화면에서 사용자가 제출하면 기록과 어긋난다. 모르면 미제출로 적지 않는다).
export const NEEDS_CHECK_TEXT = "제출 단계에서 멈춰 제출 여부를 모릅니다. 위택스 신고내역에서 접수됐는지 확인하세요. " +
  "접수되지 않은 것을 확인했으면 신고 창에서 「확인 필요 풀기」를 고르거나 py -m wetax.conversion release <신고파일>로 풀고 " +
  "다시 진행합니다. 자동 재제출하지 않습니다.";
// 기다리는 동안 목록이 검증한 한 건이 아니게 되면 알리고 화면을 옮긴 뒤 「확인 필요」로 남긴다. 확인 창이 떴거나 요청이 가는
// 중이면 사용자가 제출하는 중일 수 있어 화면을 옮기지 않고 알리기만 한다(2026-12-24).
export async function waitForUserSubmit(page, config, state, emit = () => {}) {
  const poll = config.user_submit_poll_ms ?? 1000;
  const deadline = Date.now() + (config.user_submit_wait_ms ?? USER_SUBMIT_WAIT_MS);
  const where = async () => page.evaluate(() => location.pathname);
  const ours = current => {
    try { return JSON.stringify(validationRows(current)) === JSON.stringify(state.rows); }
    catch { return false; }
  };
  const untouched = async () => {
    try {
      const current = await view(page);
      const info = await page.info?.();
      return current.pathname === VALIDATION_PATH && current.submitVisible && !info?.dialog && ours(current);
    } catch { return false; }
  };
  const listChanged = async () => {
    try {
      const current = await view(page);
      return current.pathname === VALIDATION_PATH && !ours(current);
    } catch { return false; }  // 화면이 넘어가는 중
  };
  const submitting = async () => !!(await page.info?.())?.dialog || !!page.pendingRequests?.().length;
  let changed = 0;
  const giveBack = async () => {
    if (!(await untouched())) return false;
    try {
      await page.goto(UPLOAD_URL);
      const moved = await view(page);
      if (moved.pathname === VALIDATION_PATH || moved.submitVisible) return false;
    } catch { return false; }
    delete state.history[config.sha256];
    state.status = "validated";
    await save(config.state_file, state);
    return true;
  };
  while (Date.now() < deadline) {
    try { await cancelled(config); }
    catch (error) {
      if (await giveBack()) throw new Error("취소했습니다. 제출 단추를 누르기 전이라 제출하지 않았습니다.");
      throw new Error("취소했습니다. " + NEEDS_CHECK_TEXT);
    }
    if ((await where()) === RESULT_PATH) return;
    changed = await listChanged() ? changed + 1 : 0;
    if (changed === 2) {  // 한 번은 화면이 바뀌는 순간일 수 있다
      emit(COMPARE_STEP);
      emit("대조 제출 목록: 검증한 신고 한 건이 아님 → ★ 다름 ★ 「제출」을 누르지 마세요");
    }
    if (changed >= 2 && !(await submitting())) {
      throw new Error("제출을 기다리는 동안 위택스 신고 목록이 검증한 신고와 달라져 멈췄습니다." + await leaveList(page) + " " + NEEDS_CHECK_TEXT);
    }
    await sleep(poll);
  }
  if (await giveBack()) throw new Error("제출을 기다리다 시간이 지났습니다. 제출 단추를 누르지 않아 제출하지 않았습니다. 다시 진행할 수 있습니다.");
  throw new Error("제출 결과 화면을 보지 못했습니다. " + NEEDS_CHECK_TEXT);
}

// 회계파일신고 화면을 연다. 머리글에 「로그아웃」이 남아 있어도 로그인 끊김이면 위택스가 로그인 화면을 낸다
// (2026-11-05 홈택스 실측과 같은 구조). 「다음」(서식검증)을 누르기 전이므로 자동 로그인을 한 번 하고 다시 연다.
// 자동 로그인이 없는 Ego Lite는 처음부터 로그인이 안 된 경우처럼 "login_required"를 돌려 사람에게 넘긴다.
async function openUpload(page, config, emit, driver) {
  for (let attempt = 0; ; attempt++) {
    await page.goto(UPLOAD_URL);
    await page.waitForFunction(() => {
      const shown = text => [...document.querySelectorAll("a,button")].some(e => e.textContent.trim() === text && e.getClientRects().length);
      return !!document.querySelector('input[type="file"]') || (shown("로그인") && !shown("로그아웃"));
    }, undefined, { timeout: 30000 });
    if (await page.evaluate(() => !!document.querySelector('input[type="file"]'))) return "ready";
    if (!driver?.login) return "login_required";
    if (attempt) throw new Error("위택스 로그인이 끊겨 있습니다. 다시 로그인한 뒤 검증하세요.");
    emit("STEP 로그인: 끊긴 로그인 다시 하기");
    await cancelled(config);
    await driver.login(config, page);
  }
}

export async function run(config, emit = message => console.log(message), driver = null) {
  let lock;
  let state;
  let task;
  let page;
  try {
    if (!["open", "prepare", "run", "submit"].includes(config.action)) throw new Error("지원하지 않는 위택스 작업입니다.");
    await fs.mkdir(path.dirname(config.state_file), { recursive: true });
    lock = await fs.open(config.state_file + ".lock", "wx");
    state = await load(config.state_file);
    if (config.action !== "open") {
      await fileHash(config);
      assertNotSubmitted(state.history, config.sha256);
      if (!config.owner || !Number.isSafeInteger(config.payable) || !config.year) {
        throw new Error("신고 파일에서 성명·납부할 세액·귀속연도를 읽지 못해 위택스 화면과 견줄 수 없습니다. 파일을 올리지 않고 멈췄습니다.");
      }
    }
    const spaceId = state.space_id ?? config.space_id;
    task = driver ? await driver.connect(config, state) :
      spaceId ? (config.resume_login && state.handed_off ? await takeOverTaskSpace(spaceId) : await taskSpace(spaceId)) : await taskSpace(config.space_name);
    page = task.page(state.page ?? "p1");
    state.space_id = task.spaceId;
    state.page = page.label;
    state.handed_off = false;
    await cancelled(config);
    if (config.action === "open") await page.goto("https://www.wetax.go.kr/login.do");
    else if (!(await page.url()).startsWith("https://www.wetax.go.kr/")) await page.goto(UPLOAD_URL);
    await page.waitForFunction(() => [...document.querySelectorAll("a,button")].some(e =>
      ["로그인", "로그아웃"].includes(e.textContent.trim()) && e.getClientRects().length), undefined, {timeout:30000});
    let loggedIn = await page.evaluate(() => [...document.querySelectorAll("a,button")].some(e => e.textContent.trim() === "로그아웃" && e.getClientRects().length));
    if (!loggedIn && config.action !== "open" && driver?.login) {
      await cancelled(config);
      await driver.login(config, page);
      loggedIn = await page.evaluate(() => [...document.querySelectorAll("a,button")].some(e => e.textContent.trim() === "로그아웃" && e.getClientRects().length));
      if (!loggedIn) throw new Error("Chrome 위택스 자동 로그인 완료를 확인하지 못했습니다.");
    }
    const handOffLogin = async () => {
      if (config.action !== "open") await page.goto("https://www.wetax.go.kr/login.do");
      state.status = "login_required";
      state.handed_off = true;
      await save(config.state_file, state);
      await task.handOff("login");
      emit("RESULT " + JSON.stringify({status: "login_required", space_id: task.spaceId}));
    };
    if (config.action === "open" || !loggedIn) return await handOffLogin();
    if (config.action !== "submit") {
      emit("STEP 위택스 양도소득분 회계파일신고");
      if (await openUpload(page, config, emit, driver) === "login_required") return await handOffLogin();
      await dismissKeyboardNotice(page, config);
      await cancelled(config);
      await fileHash(config);
      await page.setInputFiles('input[type="file"]', [config.filing]);
      await cancelled(config);
      for (const key of ["marker", "rows", "sha256"]) delete state[key];  // 앞 실행의 검증. 이번 확인이 끝나야 새로 적는다
      state.status = "";
      await save(config.state_file, state);
      const upload = crypto.randomUUID();
      const before = shownResult(await view(page));
      await page.evaluate(value => { document.documentElement.dataset.yangdoseoksaUpload = value; }, upload);
      emit("STEP 서식검증");
      await page.click('text="다음"');
      await page.waitForURL("**" + VALIDATION_PATH, { timeout: 30000 });
      await page.waitForFunction(() => /완료|오류/.test(document.querySelector("#titleMsg")?.textContent || ""), undefined, { timeout: 120000 });
      await dismissKeyboardNotice(page, config);
      const result = await settledResult(page, config, emit, upload, before);
      let rows;
      try { rows = validationRows(result); }
      catch (error) {  // 서식검증 오류면 오류자료를 볼 수 있게 화면을 그대로 둔다
        throw new Error(error.message + (result.errorVisible || result.title.includes("오류") ? "" : await leaveList(page)));
      }
      await requireSameFiling(page, config, rows[0], emit, config.action === "prepare");
      const marker = crypto.randomUUID();
      await page.evaluate(value => { document.documentElement.dataset.yangdoseoksaValidation = value; }, marker);
      Object.assign(state, {status: "validated", sha256: config.sha256, marker, rows, filing: config.filing});
      await save(config.state_file, state);
      emit("STEP 검증완료");
      if (config.action === "prepare") {
        emit("RESULT " + JSON.stringify({status: "validated", rows, space_id: task.spaceId}));
        return;
      }
    }
    await cancelled(config);
    // 이력을 submitting으로 남기기 전에 견준다. 사용자 제출도 자동 제출도 같다.
    const rows = await requireCurrentList(page, config, state, emit, true);
    if (config.auto_submit) {
      // 프로그램이 누르는 길은 사용자 전용 확인 창에서 「예」를 받을 때만 열린다(2026-12-18). 이력을 남기기 전에 묻는다.
      const details = [`신고 파일: ${path.basename(config.filing)}`,
        `제출 목록: ${rows[0].name} 납부할 세액 ${rows[0].payable.toLocaleString("en-US")}원`];
      if (!page.approveSubmit || !(await page.approveSubmit(config, "위택스 「제출」과 확인 창", details))) {
        throw new Error("사용자 확인 창에서 「예」를 받지 못해 제출 단추를 누르지 않았습니다. 제출은 사용자가 Chrome 화면에서 직접 하세요. " +
          "(AI·자동 작업은 여기서 멈추고 보고합니다.)");
      }
      await requireCurrentList(page, config, state, emit, false);  // 확인 창이 떠 있는 동안 목록이 바뀌었을 수 있다
    }
    state.history ??= {};
    state.status = "submitting";
    state.history[config.sha256] = {status: "submitting", at: new Date().toISOString()};
    await save(config.state_file, state);
    if (config.auto_submit) {  // 명시적으로 고를 때만 프로그램이 「제출」과 확인 창을 누른다
      emit("STEP 제출");
      const receipt = await page.click("#btnSend");
      const info = await page.info();
      const dialog = receipt?.dialog ?? info.dialog;
      if (!dialog || dialog.message !== "제출하시겠습니까?") throw new Error("제출 확인창을 확인하지 못했습니다. 화면에서 접수 여부를 확인하세요.");
      await cancelled(config);
      await fileHash(config);
      await page.acceptDialog();
      await page.waitForURL("**" + RESULT_PATH, { timeout: 60000 });
      page.endSubmit?.();
    } else {
      // 기본(2026-12-11 사용자 결정): 제출 목록에서 멈추고 사용자가 Chrome에서 「제출」과 확인 창을 직접 누르기를 기다린다.
      emit("STEP 제출 대기(사용자가 직접 제출)");
      emit("Chrome 위택스 화면에서 신고 목록을 확인하고 「제출」과 확인 창을 직접 누르세요. 제출 결과 화면이 보이면 이어서 진행합니다.");
      await waitForUserSubmit(page, config, state, emit);
      emit("STEP 접수 확인(사용자 제출)");
      await fileHash(config);
    }
    await page.waitForLoadState();
    // 결과 표는 뒤늦게 그려진다(2026-10-23 실측). 완료·실패 문구가 보일 때까지 기다리되, 못 보면 불명으로 남긴다.
    try {
      await page.waitForFunction(([name, amount]) => {
        const text = document.body.innerText;
        return /정상적으로\s*완료/.test(text) && text.includes(name) && text.includes(amount);
      }, [rows[0].name, rows[0].payable.toLocaleString("en-US")], { timeout: 30000 });
    } catch {}
    const result = await page.evaluate(() => ({pathname:location.pathname, body:document.body.innerText}));
    const status = classifyResult(result.pathname, result.body, rows);
    state.status = status;
    state.handed_off = true;
    // 납부서는 부과처리(가상계좌) 뒤에 신고내역에서 받는다. 행을 찾을 성명·금액·납기를 남긴다.
    state.history[config.sha256] = {status, at:new Date().toISOString(), rows};
    await save(config.state_file, state);
    const out = {status, rows, space_id: task.spaceId, message: status === "submitted" ? "위택스 제출 결과 화면을 확인했습니다." : "접수 완료를 확정하지 못했습니다. 위택스 제출결과조회에서 확인하세요. 재제출하지 않습니다."};
    await task.handOff("done");
    emit("RESULT " + JSON.stringify(out));
  } catch (error) {
    if (error.code === "EEXIST") emit("ERROR 다른 위택스 작업이 진행 중이거나 이전 작업이 중단되었습니다(잠금 파일이 남음). " + NEEDS_CHECK_TEXT);
    else emit("ERROR " + error.message);
  } finally {
    if (page?.submitApproved) page.endSubmit();  // 멈췄으면 사용자 확인으로 푼 잠금을 되돌린다
    if (task?.close) {
      try { await task.close(); } catch {}
    }
    if (lock) { await lock.close(); await fs.unlink(config.state_file + ".lock"); }
  }
}
