#!/usr/bin/env python3
"""インスタに画像1枚を今すぐ公開する。

7leaf_post_lab リポジトリの GitHub Actions（.github/workflows/instagram-post.yml）で
成功した手順を Python に移したもの。中身は2段階：
  ① 投稿の入れ物（コンテナ）を作る  POST /{IG_USER_ID}/media
  ② それを公開する                  POST /{IG_USER_ID}/media_publish

使い方（例）:
  # 投稿予定表から「今日（日本時間）・19:00 の時間帯」の分を投稿する（予約投稿の本番の使い方）
  python3 execution/publish_instagram_post.py --posts-json posts.json --slot 19:00

  # 投稿予定表の形式: [{"date": "2026-12-15", "time": "19:00", "image": "a.jpg", "caption": "本文"}]
  # 直近10件に同じキャプションの投稿があれば、二重投稿を防ぐため投稿せずに終わる

  # 画像とキャプションを直接指定する
  python3 execution/publish_instagram_post.py --image test002.jpeg --caption "本文"
  python3 execution/publish_instagram_post.py --image-url https://.../a.jpg --caption "本文"

  # 投稿せずに入力だけ確認する（画像 URL が開けるかも見る）
  python3 execution/publish_instagram_post.py --posts-json posts.json --date 2026-12-08 --dry-run

  # 入れ物は作れたが公開に失敗したとき：同じ入れ物で公開だけやり直す
  python3 execution/publish_instagram_post.py --creation-id 1234567890

必要な .env の項目:
  IG_ACCESS_TOKEN  アクセストークン（必須。表示・記録はしない）
  IG_USER_ID       投稿先の Instagram ユーザー ID（必須）
  IG_API_BASE      省略時 https://graph.facebook.com/v27.0
  IG_IMAGE_BASE_URL  --image にファイル名だけ渡したときの置き場所
                     （例 https://takita-creator.github.io/7leaf_post_lab）

結果は1行の JSON で標準出力に出し、.tmp/post_log.jsonl にも追記する。
終了コード: 0 = 投稿できた／投稿予定なし／dry-run OK、1 = 失敗、2 = 入力の誤り
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
JST = ZoneInfo("Asia/Tokyo")
DEFAULT_API = "https://graph.facebook.com/v27.0"
LOG_PATH = ROOT / ".tmp" / "post_log.jsonl"


class InputError(Exception):
    """入力の誤り（投稿は一切していない）。"""


class ApiError(Exception):
    """API がエラーを返した。"""


def load_dotenv(path: Path) -> None:
    """.env を読み込む（すでに環境変数にあるものは上書きしない）。"""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip().removeprefix("export ").strip()
        value = value.strip().strip('"').strip("'")
        os.environ.setdefault(key, value)


def now_jst() -> datetime:
    return datetime.now(JST)


def log(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


def graph_request(method: str, url: str, token: str, data: dict | None = None) -> dict:
    """Graph API を呼ぶ。

    トークンは 7leaf_post_lab の成功手順と同じく access_token パラメータで送る
    （Authorization: Bearer ヘッダーでは "Cannot parse access token" で拒否された）。
    POST は本文に入れ、GET だけ URL に付ける。
    """
    if method == "GET":
        sep = "&" if "?" in url else "?"
        url = f"{url}{sep}{urllib.parse.urlencode({'access_token': token})}"
        body = None
    else:
        body = urllib.parse.urlencode({**(data or {}), "access_token": token}).encode()
    req = urllib.request.Request(url, data=body, method=method)
    try:
        with urllib.request.urlopen(req, timeout=60) as res:
            return json.loads(res.read().decode())
    except urllib.error.HTTPError as e:
        detail = e.read().decode(errors="replace")
        raise ApiError(f"HTTP {e.code}: {detail}") from None
    except urllib.error.URLError as e:
        raise ApiError(f"通信エラー: {e.reason}") from None


def check_image_url(url: str) -> None:
    """画像 URL がインターネットから開けるか確認する。"""
    req = urllib.request.Request(url, method="HEAD")
    try:
        with urllib.request.urlopen(req, timeout=30) as res:
            ctype = res.headers.get("Content-Type", "")
    except urllib.error.HTTPError as e:
        raise InputError(f"画像 URL が開けません（HTTP {e.code}）: {url}") from None
    except urllib.error.URLError as e:
        raise InputError(f"画像 URL が開けません（{e.reason}）: {url}") from None
    if not ctype.startswith("image/"):
        raise InputError(f"画像ではないようです（Content-Type: {ctype or '不明'}）: {url}")


def resolve_entry(args: argparse.Namespace) -> dict | None:
    """投稿する画像とキャプションを決める。予定なしなら None。"""
    if args.posts_json:
        day = args.date or now_jst().strftime("%Y-%m-%d")
        try:
            datetime.strptime(day, "%Y-%m-%d")
            if args.slot:
                datetime.strptime(args.slot, "%H:%M")
        except ValueError:
            raise InputError(f"日付は YYYY-MM-DD、時間帯は HH:MM で指定してください（{day} {args.slot}）") from None
        posts = json.loads(Path(args.posts_json).read_text(encoding="utf-8"))
        todays = [p for p in posts if p.get("date") == day]
        if args.slot:
            matches = [p for p in todays if p.get("time") == args.slot]
        else:
            # 時間帯つきの予定を --slot なしで投稿すると、違う時間に出てしまうので止める
            if any(p.get("time") for p in todays):
                raise InputError(f"{day} の予定には時間帯（time）があります。--slot を指定してください")
            matches = todays
        if not matches:
            return None
        if len(matches) > 1:
            raise InputError(f"{day} {args.slot or ''} の予定が {len(matches)} 件あります。1件にしてください")
        entry = matches[0]
        return {"date": day, "time": entry.get("time"), "image": entry.get("image", ""),
                "caption": entry.get("caption", "")}
    if not (args.image or args.image_url):
        raise InputError("--posts-json、--image、--image-url のどれかを指定してください")
    return {"date": None, "image": args.image_url or args.image, "caption": args.caption or ""}


def to_image_url(image: str) -> str:
    if image.startswith(("http://", "https://")):
        return image
    base = os.environ.get("IG_IMAGE_BASE_URL", "").rstrip("/")
    if not base:
        raise InputError("ファイル名だけの画像には .env の IG_IMAGE_BASE_URL が必要です")
    return f"{base}/{urllib.parse.quote(image)}"


def find_duplicate(api: str, user_id: str, token: str, caption: str) -> dict | None:
    """直近の投稿に同じキャプションがあれば返す（二重投稿を防ぐ）。"""
    res = graph_request("GET", f"{api}/{user_id}/media?fields=id,caption,timestamp&limit=10", token)
    for m in res.get("data", []):
        if (m.get("caption") or "").strip() == caption.strip():
            return m
    return None


def wait_until_ready(api: str, creation_id: str, token: str, timeout: int) -> None:
    """入れ物の準備が終わる（status_code=FINISHED）まで待つ。

    元の workflow は 10 秒固定で待っていた。ここでは状態を確認しながら待つ。
    """
    deadline = time.monotonic() + timeout
    status = "UNKNOWN"
    while time.monotonic() < deadline:
        res = graph_request("GET", f"{api}/{creation_id}?fields=status_code", token)
        status = res.get("status_code", "UNKNOWN")
        if status == "FINISHED":
            return
        if status in ("ERROR", "EXPIRED"):
            raise ApiError(f"入れ物の準備に失敗（status_code={status}）")
        time.sleep(3)
    raise ApiError(f"入れ物の準備が {timeout} 秒で終わりませんでした（status_code={status}）")


def write_log(record: dict) -> None:
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with LOG_PATH.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")


def main() -> int:
    p = argparse.ArgumentParser(description="インスタに画像1枚を今すぐ公開する")
    src = p.add_mutually_exclusive_group()
    src.add_argument("--posts-json", help="投稿予定表（date / image / caption の配列）")
    src.add_argument("--image", help="画像のファイル名（IG_IMAGE_BASE_URL の下）")
    src.add_argument("--image-url", help="画像の公開 URL")
    src.add_argument("--creation-id", help="作成済みの入れ物 ID（公開だけやり直す）")
    p.add_argument("--caption", help="キャプション（--image / --image-url のとき）")
    p.add_argument("--date", help="--posts-json で使う日付 YYYY-MM-DD（省略時は今日・日本時間）")
    p.add_argument("--slot", help="--posts-json で使う時間帯 HH:MM（予定表の time と一致する分を投稿）")
    p.add_argument("--allow-duplicate", action="store_true",
                   help="直近に同じキャプションの投稿があっても投稿する")
    p.add_argument("--dry-run", action="store_true", help="投稿せずに入力の確認だけする")
    p.add_argument("--wait-timeout", type=int, default=120, help="入れ物の準備を待つ最大秒数")
    args = p.parse_args()

    load_dotenv(ROOT / ".env")
    # .env に項目だけあって値が空のときも既定値を使う
    api = (os.environ.get("IG_API_BASE") or DEFAULT_API).rstrip("/")
    user_id = os.environ.get("IG_USER_ID", "")
    token = os.environ.get("IG_ACCESS_TOKEN", "")

    record = {"started_at": now_jst().isoformat(timespec="seconds"), "user_id": user_id,
              "dry_run": args.dry_run, "result": None}

    def finish(result: str, code: int, **extra) -> int:
        record.update(result=result, finished_at=now_jst().isoformat(timespec="seconds"), **extra)
        print(json.dumps(record, ensure_ascii=False))
        if not args.dry_run:
            write_log(record)
        return code

    try:
        if not user_id:
            raise InputError(".env に IG_USER_ID がありません")
        if not token and not args.dry_run:
            raise InputError(".env に IG_ACCESS_TOKEN がありません")

        creation_id = args.creation_id
        if not creation_id:
            entry = resolve_entry(args)
            if entry is None:
                log("今日の投稿予定はありません。何もせずに終わります。")
                return finish("no_entry", 0)
            image_url = to_image_url(entry["image"])
            caption = entry["caption"]
            if not caption.strip():
                raise InputError("キャプションが空です")
            record.update(date=entry["date"], slot=entry.get("time"), image_url=image_url,
                          caption=caption)
            if entry["date"] and entry.get("time"):
                scheduled = datetime.strptime(f"{entry['date']} {entry['time']}",
                                              "%Y-%m-%d %H:%M").replace(tzinfo=JST)
                record["scheduled_at"] = scheduled.isoformat(timespec="minutes")
            log(f"画像: {image_url}")
            log(f"本文: {caption}")
            check_image_url(image_url)
            if args.dry_run:
                log("dry-run：入力は問題ありません。投稿はしていません。")
                return finish("dry_run_ok", 0)

            # 同じ予定を二度起動しても二重投稿にならないよう、直近の投稿を確認する
            if not args.allow_duplicate:
                dup = find_duplicate(api, user_id, token, caption)
                if dup:
                    log(f"同じキャプションの投稿がすでにあります（{dup.get('id')}、"
                        f"{dup.get('timestamp')}）。投稿せずに終わります。")
                    return finish("duplicate_skipped", 0, existing_post_id=dup.get("id"))

            # ① 入れ物を作る
            res = graph_request("POST", f"{api}/{user_id}/media", token,
                                {"image_url": image_url, "caption": caption})
            creation_id = res.get("id")
            if not creation_id:
                raise ApiError(f"準備に失敗: {res}")
            log(f"準備OK: {creation_id}")
        elif args.dry_run:
            log("dry-run：--creation-id の公開は確認だけでは試せません。投稿はしていません。")
            return finish("dry_run_ok", 0, creation_id=creation_id)

        record["creation_id"] = creation_id
        wait_until_ready(api, creation_id, token, args.wait_timeout)

        # ② 公開する（失敗したら、入れ物を作り直さず --creation-id でやり直す）
        res = graph_request("POST", f"{api}/{user_id}/media_publish", token,
                            {"creation_id": creation_id})
        post_id = res.get("id")
        if not post_id:
            raise ApiError(f"公開に失敗: {res}")
        log(f"投稿できました: {post_id}")
        extra = {"post_id": post_id}
        if record.get("scheduled_at"):
            delay = now_jst() - datetime.fromisoformat(record["scheduled_at"])
            extra["delay_seconds"] = int(delay.total_seconds())
            if delay.total_seconds() > 600:
                log(f"注意：予定より {int(delay.total_seconds() // 60)} 分遅れて公開されました。")
        return finish("published", 0, **extra)

    except InputError as e:
        log(f"入力エラー（投稿していません）: {e}")
        return finish("input_error", 2, error=str(e))
    except ApiError as e:
        cid = record.get("creation_id")
        log(f"API エラー: {e}")
        if cid:
            log(f"入れ物 {cid} は作成済みです。再実行する前にアカウントに投稿が出ていないか確認し、"
                f"出ていなければ --creation-id {cid} で公開だけやり直してください。")
        return finish("api_error", 1, error=str(e))


if __name__ == "__main__":
    sys.exit(main())
