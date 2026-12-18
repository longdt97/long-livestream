# Long LiveStream

Một trang điều khiển chung quản lý nhiều VPS. Mỗi VPS chạy một **trạm phát**: tự tải video từ Google Drive, tự chuẩn hóa file rồi live lên YouTube 24/7, và tự phát lại khi có sự cố.

---

## Cài đặt

### 1. Máy chạy trang điều khiển (làm một lần)

**Windows** (máy cá nhân để thử, hoặc VPS chính):
1. Giải nén gói `long-livestream-x.y.z.zip`.
2. Bấm đúp **`CaiDat.bat`**. Nếu Windows hỏi quyền thì chọn *Yes*. Nếu SmartScreen chặn thì bấm *More info → Run anyway*.
3. Chọn:
   - **[1] Trang điều khiển + trạm phát trên máy này**: dùng khi muốn thử trên máy bạn, hoặc VPS chính cũng phát luồng.
   - **[2] Chỉ trang điều khiển.**

Script tự làm hết: tải Python và ffmpeg, cài vào **`C:\Long LiveStream`**, cho chạy nền mỗi khi bật máy, tạo biểu tượng **Long LiveStream** trên màn hình, và mở trình duyệt. Lần đầu vào trang, bạn tạo mật khẩu.

**Ubuntu**: giải nén gói rồi chạy `sudo bash install.sh` (cài vào `/opt/long-livestream`).

### 2. Thêm VPS làm trạm phát: dán 1 lệnh
1. Trên trang điều khiển, bấm **+ Thêm VPS** và đặt tên.
2. Kiểm tra ô **Địa chỉ trang điều khiển**: phải là IP hoặc tên miền mà VPS truy cập được (không phải `localhost`).
3. Sao chép lệnh rồi dán vào VPS:
   - **VPS Ubuntu**: dán vào terminal, dạng `curl -fsSL "http://…/cai/…sh" | sudo bash`
   - **VPS Windows**: mở **PowerShell bằng "Run as administrator"** rồi dán, dạng `irm "http://…/cai/…ps1" | iex`

VPS sẽ tự tải mọi thứ từ chính trang điều khiển của bạn, tự cài, tự kết nối và tự chạy nền mỗi khi bật máy. **Không cần chép thư mục nào lên VPS.**

### Gỡ cài đặt / cài lại
- Windows: chạy **`C:\Long LiveStream\CaiDat.bat`** → **[3] Gỡ cài đặt** (có hỏi giữ hay xóa dữ liệu).
- Ubuntu: `sudo bash /opt/long-livestream/install.sh uninstall`.

### Chuyển từ bản cũ (v1.2 trở về trước)
Chạy `CaiDat.bat` mới. Khi được hỏi, **kéo thả thư mục cài cũ** vào cửa sổ: tool sẽ chuyển dữ liệu cũ (luồng, VPS, mật khẩu) sang. Đóng các cửa sổ chay_panel / chay_tram cũ khi được nhắc.

---

## Sử dụng
- **+ Thêm luồng**: dán khóa luồng YouTube và link Google Drive (chia sẻ ở chế độ "Bất kỳ ai có đường liên kết"). Có thể chọn VPS, hoặc để tool tự chọn VPS còn trống nhiều băng thông nhất.
- **Tự chuẩn hóa file** (bật sẵn): file chưa chuẩn được chuyển một lần về H.264 khoảng 6 Mbps, keyframe 2 giây, AAC 320k 48 kHz, độ dài tiếng bằng độ dài hình.
- **Cổng dự phòng**: dùng cùng khóa luồng với OBS (hoặc với một VPS khác đang phát cổng chính). YouTube tự chuyển sang khi luồng chính rớt. Nên đặt bitrate chuẩn hóa bằng bitrate của OBS.
- **Băng thông VPS**: menu **⋯ → Sửa tên / băng thông** để nhập mức upload của VPS. Tool cảnh báo khi các luồng dùng quá 85%.
- **Đóng trình duyệt hay tắt cửa sổ không làm dừng live.** Muốn dừng luồng, bấm **Dừng** trên trang.

## Cập nhật phiên bản
1. Tạo **mã GitHub chỉ-đọc** (fine-grained, chỉ chọn kho `long-livestream`, quyền **Contents: Read-only**), rồi dán vào **⚙ Cài đặt → Cập nhật phiên bản**.
2. Khi có bản mới, đầu trang hiện thông báo. Bấm **Cập nhật tất cả**: tool cập nhật lần lượt từng VPS rồi tới trang điều khiển, **các luồng vẫn live**.
3. Nếu bản mới lỗi trên VPS nào, VPS đó tự quay về bản cũ và quá trình cập nhật dừng lại.

## Bảo mật
- Trang điều khiển dùng http: nên chặn cổng 8800 chỉ cho IP của bạn, và dùng mật khẩu dài.
- Lệnh thêm VPS có chứa mã bí mật của VPS đó: không chia sẻ cho người khác. Nếu lỡ lộ, dùng menu **⋯ → Tạo mã kết nối mới**.
- Quên mật khẩu: trên máy chạy trang điều khiển, vào thư mục `app` và chạy `..\.venv\Scripts\python -m long_livestream set-password --data "C:\Long LiveStream\data_panel"`. Trên Ubuntu: `cd /opt/long-livestream/app && ../.venv/bin/python -m long_livestream set-password --data /opt/long-livestream/data_panel`.

## Gỡ lỗi nhanh
| Hiện tượng | Cách xử lý |
|---|---|
| VPS không lên chấm xanh | Kiểm tra Địa chỉ trang điều khiển trong lệnh, và cổng 8800 đã mở trên máy chạy trang điều khiển |
| "Link không tải được" | Chia sẻ file ở chế độ "Bất kỳ ai có đường liên kết", hoặc thêm Google API key trong Cài đặt |
| Luồng giật, tốc độ < 1x | Bitrate quá cao so với mạng upload: bật chuẩn hóa, giảm bitrate, hoặc chuyển luồng sang VPS khác |
| Xem log | Nút **Log** của từng luồng. Windows: `C:\Long LiveStream\data_agent\logs`; Ubuntu: `journalctl -u long-livestream-agent -f` |

---
Cấu trúc gói: `CaiDat.bat` và `install.sh` là trình cài đặt, thư mục `app` chứa chương trình (người dùng không cần mở).
