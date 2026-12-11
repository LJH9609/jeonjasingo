"""양도석사(읽기 전용)로 가상 사건의 신고 파일을 만들고, 양도석사가 계산한 값을 expected.json에 적는다.

이 폴더의 견본은 2026-12-11 양도석사 main(a443d3e)으로 만들었다. 다시 만들 때(양도석사 신고 파일 형식이 바뀐 뒤):
  cd <양도석사>
  .venv\Scripts\python.exe <이 파일> <양도석사 폴더> <새 폴더>
그 뒤 새 폴더의 *.01·*.Y13·expected.json을 이 폴더에 옮기고 tests/test_yangdoseoksa_filings.py를 돌린다.
가상 사건만 쓴다: 양도석사 tests/fixtures/wetax_y13/cases.json의 「시험-S4·S5」(양도박사 가상 시험 고객)과
scripts/case_v3_check.py의 가상 기준 사건(가상고객N). 사무소 값도 가상이다. 이 전자신고 시험은 양도석사를 import하지 않는다.
"""
import json, sys, tempfile
from datetime import date
from pathlib import Path

REPO = Path(sys.argv[1]); OUT = Path(sys.argv[2]); OUT.mkdir(parents=True, exist_ok=True)
sys.path.insert(0, str(REPO)); sys.path.insert(0, str(REPO / "scripts"))
from yangdoseoksa import wetax_file as w, annual, final
from yangdoseoksa.case_filing import FilingOffice, case_to_filing
from yangdoseoksa.filing import to_bytes
from yangdoseoksa.models import Case
from yangdoseoksa.tax import calculate
import case_v3_check as cv

OFFICE = FilingOffice(user_id="virtualuser", agent_name="가상세무사", agent_manage_no="T-0000-0",
                      agent_business_no="1234567891", agent_phone="01000000000")
WOFF = w.Y13Office(agent_id_number="9001011234568", agent_name="가상세무사", agent_business_no="1234567891",
                   agent_phone="01000000000", program_code="9000")
CASES = json.loads((REPO / "tests/fixtures/wetax_y13/cases.json").read_text(encoding="utf-8"))
expected = {}

def step(steps, label):
    return int(next(s["amount"] for s in steps if s["label"] == label))

def record(key, desc, conv, case, calc_steps, local_steps=None, y13=None, kind="예정"):
    assert not conv.problems, conv.problems
    data = to_bytes(conv.filing)
    (OUT / f"{key}.01").write_bytes(data)
    total = next(r for r in conv.filing.rates if r["국내외분"] == "Z" and r["세율구분"] == "00")
    e = {"desc": desc, "name": case.client, "rrn": case.id_number.replace("-", ""), "kind": kind,
         "tax_base": int(total["과세표준"]), "computed_tax": int(total["산출세액"]),
         "installment": int(total.get("분납(물납)할 세액") or 0),
         "calc_tax_base": step(calc_steps, "과세표준") if calc_steps else None,
         "calc_computed_tax": step(calc_steps, "국세 산출세액 (납부세액 아님)") if calc_steps else None}
    if y13 is not None:
        assert not y13.problems, y13.problems
        (OUT / f"{key}.Y13").write_bytes(y13.data)
        e["y13_name"] = case.client
        e["local_tax_base"] = step(local_steps, "지방소득세 과세표준")
        e["local_computed_tax"] = step(local_steps, "지방소득세 산출세액")
    expected[key] = e
    print(key, {k: v for k, v in e.items() if k not in ("rrn",)})
    print("   total keys:", [k for k in total if "분납" in k])

# 1) 1세대1주택 고가주택(S5)·2) 조특법 77조 감면(S4): .01 + .Y13
for key, sid, desc in (("one_house_high", "S5", "1세대1주택 고가주택, 지방소득세 Y13 포함"),
                       ("relief77", "S4", "조특법 77조 감면, 지방소득세 Y13 포함")):
    case = Case.from_dict(CASES[sid])
    sold = date.fromisoformat(case.sold)
    conv = case_to_filing(case, sold, office=OFFICE, prior_reports=[])
    r = calculate(case, prior_reports=[])
    y = w.case_to_y13(case, sold, office=OFFICE, wetax_office=WOFF, prior_reports=[])
    record(key, desc, conv, case, r.steps, r.local_steps, y)

# 3) 가상 기준 사건 모음: 자산 2건 묶음(04·05), 양수인 2명(08), 확정신고(고객 1)
with tempfile.TemporaryDirectory() as tmp:
    store = cv.build_virtual_collection(Path(tmp))
    store.save_settings(OFFICE.to_settings())
    rev = {}
    for row in store.list_cases():
        c, r = store.load(row["id"]); rev[c.id] = r
    by = {c.id[-2:]: store.load(c_id)[0] for c_id in rev for c in [store.load(c_id)[0]]}
    def prelim(cid, key, desc):
        case = by[cid]
        priors, group = annual.annual_context(store, case)
        bundle = annual.compute_bundle(group, priors) if len(group) > 1 else None
        conv = case_to_filing(group[0], cv.WRITTEN_ON, office=OFFICE, prior_reports=priors, bundle=bundle)
        steps = None if bundle else calculate(group[0], prior_reports=priors).steps
        record(key, desc, conv, group[0], steps)
    prelim("04", "two_assets_same_day", "같은 날 자산 2건 묶음 예정신고")
    prelim("08", "two_buyers_building", "일반건물, 양수인 2명, 경비 여러 줄")
    from dataclasses import replace as _r
    case = _r(by["09"], installment="한도까지")
    priors, group = annual.annual_context(store, case)
    conv = case_to_filing(case, cv.WRITTEN_ON, office=OFFICE, prior_reports=priors)
    record("installment", "분납(한도까지), 단기 보유", conv, case, calculate(case, prior_reports=priors).steps)
    by["13"].prelim_checks = {"prelim_filed": True}
    store.save(by["13"], rev[by["13"].id])
    by["13"] = store.load(by["13"].id)[0]
    res = final.final_return(store, by["13"])
    assert not res.issues, res.issues
    conv = case_to_filing(res.cases[0], date(2026, 5, 10), office=OFFICE, prior_reports=res.reports, bundle=res)
    record("final_2025", "확정신고(2025년 양도 1건)", conv, res.cases[0], None, kind="확정")

(OUT / "expected.json").write_text(json.dumps(expected, ensure_ascii=False, indent=1), encoding="utf-8")
