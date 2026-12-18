# Nhật ký thay đổi

## v1.3.0
- **Cài đặt gọn**: gói chỉ còn `CaiDat.bat` (Windows), `install.sh` (Ubuntu) và thư mục `app`.
- `CaiDat.bat` tự xin quyền admin, tự tải Python và ffmpeg (không cần cài sẵn gì), cài cố định vào `C:\Long LiveStream`, chạy nền mỗi khi bật máy, tạo biểu tượng trên màn hình. Có lựa chọn gỡ cài đặt, và chuyển dữ liệu từ bản cũ.
- **Thêm VPS bằng 1 lệnh**: trang điều khiển tạo sẵn lệnh cho Ubuntu (`curl … | sudo bash`) và Windows (`irm … | iex`). VPS tự tải mọi thứ từ trang điều khiển, không cần chép thư mục.
- Sửa được "Địa chỉ trang điều khiển" ngay trong hộp thoại Thêm VPS, có cảnh báo khi còn để localhost.
- Chạy nền trên Windows không còn bị Windows tự tắt sau 3 ngày (giới hạn mặc định của Task Scheduler).

## v1.2.0
- **Tự chuẩn hóa file** (bật sẵn cho mọi luồng). Sau khi tải, tool kiểm tra bitrate, keyframe và âm thanh. Nếu chưa chuẩn, tool chuyển một lần về H.264 khoảng 6 Mbps, keyframe 2 giây, AAC 320k 48 kHz, và cắt cho độ dài tiếng bằng độ dài hình để điểm nối khi lặp không bị chồng tiếng. File đã chuẩn thì giữ nguyên. Việc chuyển đổi chạy ở mức ưu tiên thấp để không ảnh hưởng các luồng đang live.
- Luồng **đang live** cần chuẩn hóa (vd sau khi cập nhật, hoặc vừa bật chuẩn hóa) sẽ được chuẩn hóa ngầm, không ngắt live. Khi xong, bấm Dừng rồi Chạy để dùng bản chuẩn.
- Nhãn **"⚠ Bitrate cao"** cho luồng có bitrate vượt mức YouTube khuyên dùng, và nhãn "Đã chuẩn hóa" kèm bitrate thực tế.
- **Băng thông VPS**: đặt mức upload cho từng VPS (menu ⋯ → Sửa tên / băng thông). Mỗi VPS có thanh "đang dùng / tối đa". Tool cảnh báo khi vượt 85%, và chế độ "tự chọn VPS" ưu tiên VPS còn trống nhiều băng thông nhất.
- Cài đặt bitrate chuẩn hóa mặc định, và bitrate riêng cho từng luồng (dùng khi làm dự phòng cho OBS).
- Khi luồng bị phát lại vì tốc độ tụt, thông báo gợi ý kiểm tra băng thông upload của VPS.
- Sửa cấu hình luồng thì tool thử lại ngay, không phải chờ hết lượt chờ cũ.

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
