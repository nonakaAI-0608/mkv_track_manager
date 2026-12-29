# MKV トラック管理（mkv_track_manager）

指定フォルダの MKV から、選んだ字幕・音声・映像トラックを削除して同じファイル名で置き換える Windows 向け GUI ツールです。
トラックの名前・言語・既定／強制フラグの変更もできます。mkvmerge で再多重化するだけなので、再エンコードはしません。

## 必要なもの
- Windows 10 / 11
- MKVToolNix の mkvmerge.exe（v98.0 を同梱。別の版を使いたい場合は [MKVToolNix](https://mkvtoolnix.download/) から入手）
- 任意：mkvpropedit.exe（同梱していません。MKVToolNix をインストールすると、名前や言語だけの変更が速くなります）
- ソース版のみ：Python 3.10 以降（python.org 版。インストール時に Tcl/Tk と Python Launcher を含める）

## インストール
### EXE 版（おすすめ・Python 不要）
1. [Releases](https://github.com/nonakaAI-0608/mkv_track_manager/releases/latest) から `mkv_track_manager_vX.Y.Z_exe.zip` をダウンロードして展開します。
2. フォルダの中の `mkv_track_manager.exe` をダブルクリックします（`_internal` フォルダも必要です）。

### ソース版
1. Releases の「Source code (zip)」をダウンロードして展開するか、`git clone` します。
2. `start.bat` をダブルクリックします。初回のみ tkinterdnd2 を `vendor\` に自動インストールします。

同梱の `mkvmerge.exe` を自動で使います。別の mkvmerge を使う場合は、画面下部の「詳細設定」を開いて「参照…」で指定します。

## 使い方
詳しい操作説明は [README.txt](README.txt) を参照してください。
設定は `%LOCALAPPDATA%\MKVTrackManager\settings.json` に保存されます。

## テスト
```powershell
py -3 -m unittest discover -p "test_*.py"
```

## ライセンス
MIT License（[LICENSE](LICENSE)）。
同梱の `mkvmerge.exe` は MKVToolNix の一部で、GPL-2.0 で配布されています（[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)）。
