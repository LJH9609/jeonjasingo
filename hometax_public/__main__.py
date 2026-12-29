"""다른 프로그램이 전자신고 전용 환경에서 한 건씩 호출하는 UTF-8 JSON 입출력."""

from dataclasses import asdict
import json
import sys

from . import business_status, industry


def lookup(request):
    match request:
        case {"operation": "industry", "year": int(year), "code": str(code)}:
            result = industry(year, code)
        case {"operation": "business_status", "number": str(number)}:
            result = business_status(number)
        case _:
            raise ValueError
    if result is None:
        return {"status": "not_found"}
    return {"status": "ok", "result": asdict(result)}


def main() -> int:
    try:
        response = lookup(json.loads(sys.stdin.buffer.read().decode("utf-8-sig")))
    except ValueError:
        response = {"status": "invalid_input"}
    except Exception:
        # 브라우저 예외에는 입력값이 포함될 수 있다.
        response = {"status": "unverified"}
    print(json.dumps(response))
    return 0 if response["status"] in ("ok", "not_found") else 1


if __name__ == "__main__":
    sys.exit(main())
