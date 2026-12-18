# Nhật ký thay đổi

## v1.1.0
- **Cập nhật qua GitHub**: trang điều khiển tự kiểm tra bản mới mỗi 30 phút. Bấm "Cập nhật tất cả" để cập nhật lần lượt từng VPS rồi tới trang điều khiển.
- **Cập nhật không làm rớt live**: ffmpeg chạy tách riêng khỏi trạm. Trạm khởi động lại (do cập nhật hay do lỗi) sẽ nhận lại ffmpeg đang phát.
- **Tự quay về bản cũ** nếu bản mới không chạy ổn trong 150 giây. Khi đó quá trình cập nhật dừng lại và trang điều khiển báo lỗi.
- Thêm bộ giám sát `run.py`: tự chạy lại trạm và trang điều khiển khi bị thoát, tự cài thư viện mới nếu bản mới cần.
- Tự tắt các ffmpeg "mồ côi" (luồng đã bị xóa trong lúc trạm tắt).
- Mỗi VPS hiện số phiên bản, kèm nhãn "cần cập nhật" khi có bản mới.

## v1.0.0
- Bản đầu tiên:
  - Trang điều khiển chung cho nhiều VPS.
  - Tải video từ Google Drive (tải tiếp khi mạng rớt, kiểm tra md5).
  - Phát RTMPS cổng chính và cổng dự phòng, hẹn giờ, giới hạn thời gian live.
  - Tự phát lại khi crash, treo hoặc tốc độ tụt.
  - Cảnh báo, tự dọn ổ.
