# Showroom録画くん

登録したSHOWROOMユーザーを30秒ごとにチェックし、配信開始で自動録画するNAS用アプリ。
録画後24時間でYouTubeへ限定公開アップロードし、完了後にローカルファイルを削除する。

- 管理画面: http://<NASのIP>:3200/
- 保存先: `RECORDINGS_PATH` で指定したフォルダ配下にユーザー名ごとのフォルダを作成
- ファイル名: 日付_名前_タイトル_開始時刻.mp4

## 起動

```bash
echo "RECORDINGS_PATH=/path/to/recordings" > .env
docker compose up -d --build
```
