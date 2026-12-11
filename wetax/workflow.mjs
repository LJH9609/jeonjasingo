// 화면 판단은 관찰한 DOM에 한정한다. 알 수 없는 상태를 신고 성공으로 바꾸지 않는다.
export const UPLOAD_URL = "https://www.wetax.go.kr/etr/lit/b0703/B070301M10.do";
export const VALIDATION_PATH = "/etr/lit/b0703/B070301M11.do";
export const RESULT_PATH = "/etr/lit/b0703/B070301M12.do";

export function validationRows(view) {
  if (!view.title?.replace(/\s/g, "").includes("신고서식검증이완료되었습니다.")) {
    throw new Error(view.title?.includes("오류") ? "위택스 서식검증 오류입니다. 화면의 오류자료를 확인하세요." : "위택스 검증이 완료되지 않았습니다.");
  }
  if (!view.submitVisible || view.errorVisible || view.rows.length !== 1) {
    throw new Error("오류 없는 단일 신고 목록을 확인하지 못했습니다. 제출하지 않습니다.");
  }
  const cells = view.rows[0];
  if (cells.length !== 6 || cells[0] !== "1" || !cells[2] || !/^\d{4}$/.test(cells[3]) ||
      !/^\d{4}-\d{2}-\d{2}$/.test(cells[4]) || !/^\d[\d,]*$/.test(cells[5])) {
    throw new Error("위택스 제출 목록 구조가 달라졌습니다. 제출하지 않습니다.");
  }
  return [{ jurisdiction: cells[1], name: cells[2], year: cells[3], due_date: cells[4], payable: Number(cells[5].replaceAll(",", "")) }];
}

export function assertPending(state, { sha256, marker, rows, pathname }) {
  if (state.status !== "validated" || state.sha256 !== sha256 || marker !== state.marker ||
      pathname !== VALIDATION_PATH || JSON.stringify(rows) !== JSON.stringify(state.rows)) {
    throw new Error("검증한 파일 또는 위택스 화면이 변경되었습니다. 다시 검증하세요.");
  }
}

export function assertNotSubmitted(history, sha256) {
  if (["submitting", "submitted", "submission_unknown"].includes(history?.[sha256]?.status)) {
    if (history[sha256].status === "submitting") throw new Error("이 파일은 제출 단계에서 멈춰 제출 여부를 모릅니다. 위택스 신고내역에서 접수됐는지 확인하세요. 접수되지 않은 것을 확인했으면 신고 창에서 「확인 필요 풀기」를 고르거나 py -m wetax.conversion release <신고파일>로 풀고 다시 진행합니다. 자동 재제출하지 않습니다.");
    throw new Error("이 파일은 제출했거나 접수 여부가 불명확합니다. 위택스 신고내역을 확인하세요. 자동 재제출하지 않습니다.");
  }
}

export function classifyResult(pathname, body, rows = []) {
  if (pathname !== RESULT_PATH) return "submission_unknown";
  // 2026-10-23 실제 제출 화면: 접수번호 없이 완료 문구와 제출한 행(성명·납부예정금액)만 보인다.
  const row = rows.length === 1 ? rows[0] : null;
  if (row && /회계파일신고가\s*정상적으로\s*완료되었습니다/.test(body) && body.includes(row.name) &&
      body.includes(row.payable.toLocaleString("en-US")) && !/(실패|오류)/.test(body.split("신고내역")[0])) return "submitted";
  // M12 경로는 공개 화면 스크립트에서 확인. 완료 문구와 접수번호는 실제 제출 전 미검증이다.
  if (/(신고|제출|접수).{0,12}(완료|성공|정상)|(정상적으로).{0,12}(신고|제출|접수)/s.test(body) &&
      /(접수번호|신고번호|전자납부번호)\s*[:：]?\s*\d[\d-]{9,}/.test(body) && !/(제출|신고|접수).{0,10}(실패|불가|오류)/s.test(body)) return "submitted";
  return "submission_unknown";
}
