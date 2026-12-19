<div align="center">

<img src="https://raw.githubusercontent.com/JJJJSTIYYYY/alira/develop/docs/image/alira.png" alt="Alira" height="300">

[![PyPI](https://img.shields.io/pypi/v/alira-harness.svg)](https://pypi.org/project/alira-harness/)
![Python](https://img.shields.io/badge/Python-3.12+-3776AB?style=flat&logo=python)
[![License](https://img.shields.io/badge/License-GPL--3.0--only-blue?style=flat)](https://github.com/JJJJSTIYYYY/alira/blob/develop/LICENSE)
[![Discord](https://img.shields.io/badge/Discord-Join%20Us-5865F2?style=flat&logo=discord&logoColor=white)](https://discord.gg/tUCQthwK5)
[![QQグループ](https://custom-icon-badges.demolab.com/badge/QQ群-639459172-00BFFF?style=flat&logo=tencent-qq)](https://qun.qq.com/universal-share/share?ac=1&authKey=ommoQrT2zhzHU%2FUxv8pfGCJbNifW%2BJyUAFBkNdzkHTPUxdxCnlgxm5aNgGslTmdE&busi_data=eyJncm91cENvZGUiOiI2Mzk0NTkxNzIiLCJ0b2tlbiI6Im9ZZkdNUWZnSVV1Y2REeUhKNnlTbWEwc05Bb093djRzUXdXNE55dklBVnlBQk9XbGNpS0ZXSDlzK3orSW1sQ3YiLCJ1aW4iOiIzMTI5NDI0NTcyIn0%3D&data=OGTchcr80RAQg8Z8_GZTdvBb7kZDeM9B3hHcNqLaAX2ZK_KYq260C4CubblEBT1bK5fP6zgtnCk2D8fIoph1ZQ&svctype=4&tempid=h5_group_info)

[クイックスタート](https://github.com/JJJJSTIYYYY/alira/blob/develop/README.ja.md#クイックスタート) · [ドキュメント](docs/README.md) · [問題の報告](https://github.com/JJJJSTIYYYY/alira/issues)

[简体中文](README.md) · [English](README.en.md) · [日本語](README.ja.md)

</div>

Alira は、AI エージェントアプリケーション向けの Python モジュール型フレームワークです。Alira モジュール宣言、依存関係管理、ライフサイクル管理、イベント通信の基盤を提供します。

## クイックスタート

Python 3.12+ と uv が必要です。ソースコードからフレームワークの環境を準備します：

```bash
git clone https://github.com/JJJJSTIYYYY/alira.git
cd alira
uv sync --locked
uv run alira
# y/Y を入力してユーザー用のグローバルコマンドをインストールした後：
alira list
```

## 組み込み Alira モジュール

- [] agent: エージェントのランタイムを提供し、apixis を使用してエージェントの実行グラフを構築
- [] database: SQLite データベースに基づくデータストレージサービスを提供
- [] mcp: FastMCP に基づく MCP 拡張を提供
- [] docker-sandbox: Docker サンドボックスに基づく隔離環境へのコマンドラインインターフェースを提供
- [] cron: 定期タスクのスケジューリングを提供する定期実行システム
- [] plugin: ホットリロード対応のプラグインシステム
- [] web: 組み込みの FastAPI サービスと Vue フロントエンド
- [] app: 組み込みの Electron クライアント

## ドキュメント

| 対象読者 | ドキュメント | 内容 |
| --- | --- | --- |
| Alira ユーザー | [ユーザーガイド](docs/guides/README.md) | 環境の準備、コマンド、設定、よくある質問 |
| フレームワーク開発者 | [フレームワーク開発](docs/development/README.md) | 実装の詳細、責務の境界、重要な決定、コードレビュー |
| Alira モジュール開発者 | [モジュール開発](docs/modules/README.md) | モジュール規約、ライフサイクル、インターフェース、モジュール通信の規約 |

[ドキュメント一覧](docs/README.md) · [システムファイルと読み書きの流れ](docs/guides/system-files.md)（中国語）。

## コミュニティ

[QQグループ](https://qun.qq.com/universal-share/share?ac=1&authKey=ommoQrT2zhzHU%2FUxv8pfGCJbNifW%2BJyUAFBkNdzkHTPUxdxCnlgxm5aNgGslTmdE&busi_data=eyJncm91cENvZGUiOiI2Mzk0NTkxNzIiLCJ0b2tlbiI6Im9ZZkdNUWZnSVV1Y2REeUhKNnlTbWEwc05Bb093djRzUXdXNE55dklBVnlBQk9XbGNpS0ZXSDlzK3orSW1sQ3YiLCJ1aW4iOiIzMTI5NDI0NTcyIn0%3D&data=OGTchcr80RAQg8Z8_GZTdvBb7kZDeM9B3hHcNqLaAX2ZK_KYq260C4CubblEBT1bK5fP6zgtnCk2D8fIoph1ZQ&svctype=4&tempid=h5_group_info) · [Discord](https://discord.gg/tUCQthwK5)

[Issues](https://github.com/JJJJSTIYYYY/alira/issues) での問題の報告やアイデアの議論、プルリクエストの送信を歓迎します。

## ライセンス

Copyright (C) 2026 JJJJSTIYYYY

Alira は [GNU GPL v3.0（このバージョンのみ）](https://github.com/JJJJSTIYYYY/alira/blob/develop/LICENSE) の下で公開されています。このライセンスの条項に従って再配布および変更できます。いかなる保証も提供しません。

<div align="center">

<img src="https://raw.githubusercontent.com/JJJJSTIYYYY/alira/develop/docs/image/alira-icon.png" alt="Alira" height="150">

</div>

## 用語

| 用語 | 本文での意味 |
| --- | --- |
| Alira モジュール | `module.yaml` で定義し、`main.py` を通じて Alira のライフサイクルに組み込む機能単位。Python のモジュールやパッケージとは区別します。 |
