#!/usr/bin/env python3
"""インスタ投稿用アクセストークンが使えるか、いつ期限が切れるかを確認する。

Meta の debug_token（GET /debug_token?input_token=...）で、有効かどうか・期限・権限を調べる。
予約投稿の直前に呼んで、期限切れで投稿が落ちるのを防ぐためのもの。

使い方:
  python3 execution/check_token.py              # 期限まで7日を切ったら警告
  python3 execution/check_token.py --warn-days 14

必要な .env の項目:
  IG_ACCESS_TOKEN  調べるトークン（必須。表示・記録はしない）
  IG_API_BASE      省略時 https://graph.facebook.com/v27.0
  FB_APP_ID / FB_APP_SECRET  任意。あれば「アプリ ID|シークレット」で問い合わせる。
                   なければトークン自身で問い合わせる（アプリの開発者のトークンなら通る）

結果は1行の JSON で標準出力に出す。
終了コード: 0 = 問題なし、3 = 期限が近い（警告）、1 = 使えない／API エラー、2 = 入力の誤り
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.parse
from datetime import datetime

from publish_instagram_post import DEFAULT_API, JST, ROOT, ApiError, graph_request, load_dotenv

PERMISSIONS_NEEDED = ("instagram_basic", "instagram_content_publish")


def fmt_ts(ts: int) -> str | None:
    """Unix 時刻を日本時間の文字列に。0 は「期限なし」。"""
    if not ts:
        return None
    return datetime.fromtimestamp(ts, JST).isoformat(timespec="minutes")


def main() -> int:
    p = argparse.ArgumentParser(description="アクセストークンの有効性と期限を確認する")
    p.add_argument("--warn-days", type=int, default=7, help="期限まで何日を切ったら警告するか")
    args = p.parse_args()

    load_dotenv(ROOT / ".env")
    api = (os.environ.get("IG_API_BASE") or DEFAULT_API).rstrip("/")
    token = os.environ.get("IG_ACCESS_TOKEN", "")
    app_id = os.environ.get("FB_APP_ID", "")
    app_secret = os.environ.get("FB_APP_SECRET", "")

    def out(record: dict, code: int) -> int:
        record["checked_at"] = datetime.now(JST).isoformat(timespec="seconds")
        print(json.dumps(record, ensure_ascii=False))
        return code

    if not token:
        print(".env に IG_ACCESS_TOKEN がありません", file=sys.stderr)
        return out({"result": "input_error", "error": "IG_ACCESS_TOKEN missing"}, 2)

    access = f"{app_id}|{app_secret}" if app_id and app_secret else token
    url = f"{api}/debug_token?{urllib.parse.urlencode({'input_token': token})}"
    try:
        data = graph_request("GET", url, access).get("data", {})
    except ApiError as e:
        print(f"API エラー: {e}", file=sys.stderr)
        if access == token:
            print("トークン自身では調べられない場合は、.env に FB_APP_ID と FB_APP_SECRET を"
                  "追加してください。", file=sys.stderr)
        return out({"result": "api_error", "error": str(e)}, 1)

    now = datetime.now(JST).timestamp()
    expires_at = int(data.get("expires_at") or 0)
    data_expires_at = int(data.get("data_access_expires_at") or 0)
    # 早く来るほうの期限で判断する（0 = 期限なし）
    deadlines = [t for t in (expires_at, data_expires_at) if t]
    nearest = min(deadlines) if deadlines else 0
    days_left = round((nearest - now) / 86400, 1) if nearest else None
    scopes = data.get("scopes", [])
    missing = [s for s in PERMISSIONS_NEEDED if s not in scopes]

    record = {
        "valid": bool(data.get("is_valid")),
        "type": data.get("type"),
        "app": data.get("application"),
        "expires_at": fmt_ts(expires_at),
        "data_access_expires_at": fmt_ts(data_expires_at),
        "days_left": days_left,
        "scopes": scopes,
        "missing_permissions": missing,
    }

    if not record["valid"]:
        reason = (data.get("error") or {}).get("message", "理由不明")
        print(f"このトークンは使えません: {reason}", file=sys.stderr)
        return out({**record, "result": "invalid", "error": reason}, 1)
    if missing:
        print(f"投稿に必要な権限が足りません: {', '.join(missing)}", file=sys.stderr)
        return out({**record, "result": "missing_permissions"}, 1)
    if days_left is not None and days_left < args.warn_days:
        print(f"期限まで残り {days_left} 日です。トークンを更新してください。", file=sys.stderr)
        return out({**record, "result": "expiring_soon"}, 3)

    left = "期限なし" if days_left is None else f"残り {days_left} 日"
    print(f"トークンは使えます（{left}）", file=sys.stderr)
    return out({**record, "result": "ok"}, 0)


if __name__ == "__main__":
    sys.exit(main())
