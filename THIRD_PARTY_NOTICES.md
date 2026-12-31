# 外部のソフトウェアとサービス

配布物には Python 本体、外部パッケージ、フォント、ブラウザ、AIモデルを同梱しません。Windows 版の実行と標準の回帰検査には利用者が用意した Python 3.13 の標準ライブラリを使います。単体版のHTMLはブラウザ標準の機能だけで動作します。Windows版の独立窓には Microsoft Edge を使います。

Windows用の任意のセットアップは、端末の .NET Framework と Windows Script Host のショートカット機能を使います。これらの実行環境やコンパイラは同梱しません。

開発用の任意検査 `checks/browser_notes.py` だけが [Playwright for Python](https://github.com/microsoft/playwright-python) とインストール済みのChromeまたはEdgeを使用します。これらは付属しません。起動、コツの受け渡し、標準の回帰検査にはPlaywrightは不要です。

ChatGPT と Codex は OpenAI の、Muse と Muse Code は Meta のサービスです。利用条件、データの扱い、接続可否は各提供元の規定と使用環境を確認してください。本ソフトウェアは各社との提携を示すものではありません。MCP はツール連携用の公開プロトコルです。
