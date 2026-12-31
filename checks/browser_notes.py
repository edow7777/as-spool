"""Optional end-to-end checks of the bundled offline page. No account or user profile."""
import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
BOOK = ROOT / "dot" / "コツ帳.html"
PROPOSAL = """【仕事のコツ帳｜候補】
作業：work
見出し：見出しを短くする
きっかけ：長い題名を直した
使う場面：展示会の掲示
次にすること：見出しを一行に収める
理由：別の見出しと混ざらないため
根拠：練習用の掲示で確認した
【ここまで】"""


def exercise(browser):
    # Keep the OS clipboard untouched and also cover browsers without write access.
    context = browser.new_context(offline=True, accept_downloads=True,
                                  viewport={"width": 1280, "height": 800})
    context.add_init_script("""
        Object.defineProperty(navigator,"clipboard",{value:{writeText:async text=>{
          if(window.noCopy)throw Error("disabled");window.copied=text;
        }}});
    """)
    page = context.new_page()
    page.set_default_timeout(6000)
    errors, remote = [], []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("request", lambda r: remote.append(r.url) if r.url.startswith(("http:", "https:")) else None)
    page.on("dialog", lambda d: d.accept())
    page.goto((ROOT / "はじめに.html").as_uri())
    page.get_by_role("link", name="コツ帳を開く", exact=False).click()
    page.wait_for_url(BOOK.as_uri())

    def field(ident):
        return page.locator("#" + ident)

    def click(ident):
        field(ident).click()

    def save(ident):
        with page.expect_download() as event:
            click(ident)
        return event.value.path().read_text("utf-8")

    def check_width():
        for width in (360, 1280):
            page.set_viewport_size({"width": width, "height": 780})
            assert page.evaluate("""() => [document.documentElement,
                ...document.querySelectorAll("dialog[open],dialog[open] .dbody")]
                .every(e=>e.scrollWidth<=e.clientWidth+1)"""), width

    def paste(text):
        click("receive")
        field("proposal").fill(text)
        click("check")

    def reject(text):
        paste(text)
        assert field("error").inner_text() and not field("adopt").is_visible()
        click("clear")
        click("close")

    check_width()
    click("try")
    page.get_by_text("【変更なし】", exact=True).click()
    click("practiceAdopt")
    click("practiceUse")
    check_width()
    assert "【変更なし】終了" in field("body").inner_text()
    click("practiceFinish")
    assert field("home").is_visible() and not field("library").is_visible()
    paste(PROPOSAL)
    click("skip")
    assert field("home").is_visible()
    paste(PROPOSAL)
    click("adopt")
    reject(PROPOSAL)
    click("add")
    for key, text in (("title", "別のコツ"), ("scope", "別の仕事"), ("resolution", "別の手順")):
        field("entry-" + key).fill(text)
    click("check")
    click("adopt")
    raw = save("save")
    book = json.loads(raw)
    assert book["revision"] == 2 and len(book["items"]) == 2
    assert "練習用の掲示" not in raw and "変更なし" not in raw
    page.evaluate("window.oldURL=URL.createObjectURL;URL.createObjectURL=()=>{throw Error('test')};void 0")
    click("save")
    assert not field("ack").is_visible() and "未保存の変更あり" in field("state").inner_text()
    page.evaluate("URL.createObjectURL=window.oldURL;void 0")
    assert save("save") == raw
    click("ack")
    page.reload()
    field("file").set_input_files({"name": "all.json", "mimeType": "application/json", "buffer": raw.encode()})
    click("adopt")
    field("note0").check()
    field("query").fill("別の仕事")
    assert "1件" in field("hiddenPicks").inner_text()
    click("export")
    check_width()
    shared = field("out").input_value()
    assert "見出しを一行に収める" in shared and "別の" not in shared and "根拠：" not in shared
    page.evaluate("window.noCopy=true")
    click("copy")
    assert "自動コピーできません" in field("body").inner_text()
    page.evaluate("window.noCopy=false")
    click("copy")
    assert page.evaluate("window.copied") == shared
    click("compare")
    page.get_by_text("反映を確認", exact=True).click()
    click("record")
    assert "反映 1件" in field("receiptStatus").inner_text()
    click("export")
    click("copy")
    assert "使用は未確認" in field("receiptStatus").inner_text()
    page.locator("#dialog summary").click()
    selected = save("download")
    click("close")
    assert json.loads(selected)["items"] == book["items"][:1]
    reject(selected)
    reject(shared)
    reject(raw.replace('"title":', '"title":"重複","title":', 1))
    reject(json.dumps(dict(book, items=[book["items"][0]], revision=3)))
    reject(json.dumps(dict(book, items=[dict(book["items"][0], resolution="別案"), book["items"][1]])))
    field("query").fill("")
    page.get_by_role("button", name=book["items"][0]["title"] + "を編集", exact=True).click()
    field("entry-resolution").fill("見出しを15字以内にする")
    click("check")
    click("adopt")
    edited = json.loads(save("save"))
    assert edited["items"][1] == book["items"][1] and edited["revision"] == 3
    assert edited["items"][0]["id"] == book["items"][0]["id"]
    click("undo")
    click("confirmUndo")
    restored = json.loads(save("save"))
    assert restored["revision"] == 4 and restored["items"] == book["items"]
    click("ack")
    click("allText")
    text = save("saveTextFile")
    click("close")
    page.reload()
    paste(text)
    click("adopt")
    assert json.loads(save("save")) == restored
    assert not errors and not remote, (errors, remote)
    context.close()


def main():
    parser = argparse.ArgumentParser(description="単体版の練習・保存・選択・修正をオフラインで確認します。")
    parser.add_argument("channel", choices=("chrome", "msedge"))
    args = parser.parse_args()
    if not __debug__:
        parser.error("通常モードで実行してください。")
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        parser.error("開発用の検査には Playwright for Python が必要です。docs/release.md を参照してください。")
    with sync_playwright() as pw:
        with pw.chromium.launch(channel=args.channel, headless=True) as browser:
            exercise(browser)
            print(json.dumps({"ok": True, "channel": args.channel, "version": browser.version}))


if __name__ == "__main__":
    sys.exit(main())
