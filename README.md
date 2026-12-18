# Long LiveStream

Một trang điều khiển chung quản lý nhiều VPS. Mỗi VPS chạy một **trạm phát**, tự tải video từ Google Drive và live lên YouTube 24/7.

## Bản này có gì

- **Trang điều khiển web** (mở bằng máy tính hoặc điện thoại):
  - Xem tất cả VPS và tất cả luồng trên một màn hình, lọc theo VPS hoặc trạng thái, tìm theo tên.
  - Thêm, sửa, chạy, dừng, xóa luồng, xem log từng luồng.
  - Khi thêm luồng có thể chọn VPS, hoặc để tool **tự chọn VPS đang rảnh nhất**.
  - Có cảnh báo khi luồng rớt, VPS mất kết nối, hoặc tải file lỗi.
- **Trạm phát chạy độc lập**: trang điều khiển bị sập thì các luồng vẫn live. VPS khởi động lại thì luồng nào đang bật sẽ tự live lại.
- **Tải từ Google Drive**:
  - Mỗi VPS chỉ tải một file một lần, các luồng dùng chung file đó.
  - Mạng rớt giữa chừng thì tải tiếp từ chỗ dừng.
  - Kiểm tra ổ cứng trước khi tải, kiểm tra md5 sau khi tải (nếu có API key).
  - Báo rõ khi Google Drive tạm khóa tải và tự thử lại sau.
- **Phát lên YouTube**:
  - Dùng RTMPS (mã hóa), có lặp video, giới hạn thời gian live, hẹn giờ theo giờ VN.
  - Phát được vào **cổng chính** hoặc **cổng dự phòng**, để làm dự phòng cho OBS hoặc phát song song từ 2 VPS.
- **Tự canh luồng**:
  - Tự phát lại khi ffmpeg crash, khi luồng bị treo quá 15 giây, hoặc khi tốc độ phát tụt kéo dài.
  - Khoảng chờ giữa các lần thử giãn dần, để không gửi kết nối liên tục lên YouTube.
- **Tự dọn ổ**: xóa file video không còn luồng nào dùng. File log có giới hạn dung lượng.
- **Cập nhật qua GitHub không rớt live**: trang điều khiển báo khi có bản mới. Bấm "Cập nhật tất cả" thì tool cập nhật lần lượt từng VPS, ffmpeg vẫn phát trong lúc trạm khởi động lại. Bản mới lỗi thì VPS đó tự quay về bản cũ.
- **An toàn**:
  - Khóa luồng được lưu mã hóa, che trong log, và mã hóa khi gửi từ trang điều khiển xuống trạm.
  - Mỗi máy chỉ chạy được một trạm, để không phát trùng một luồng hai lần.

---

## Thử nhanh trên máy tính của bạn (Windows)

1. Cài **Python 3.11 trở lên** từ python.org (nhớ tick "Add python.exe to PATH").
2. Chép `ffmpeg.exe` và `ffprobe.exe` vào thư mục `tools` (xem `tools/HUONG_DAN_FFMPEG.txt`).
3. Bấm đúp **`chay_panel.bat`**. Lần đầu sẽ mất 1–2 phút để cài thư viện.
4. Mở trình duyệt vào **http://localhost:8800** và tạo mật khẩu.
5. Bấm **+ Thêm VPS**, đặt tên (vd "Máy của tôi"), rồi sao chép lệnh **VPS Windows**.
6. Mở CMD trong thư mục Long-LiveStream, dán lệnh vừa sao chép và bấm Enter. Trạm sẽ hiện chấm xanh trên trang.
7. Bấm **+ Thêm luồng**, dán khóa luồng và link Google Drive.

> Gợi ý: lần đầu nên thử với một sự kiện live **không công khai** để kiểm tra.

## Triển khai thật trên các VPS

**Bước 1 — Trang điều khiển** (đặt trên VPS ổn định nhất):
- Ubuntu: chép thư mục lên VPS rồi chạy `sudo bash install_ubuntu.sh panel`
- Windows: chạy `chay_panel.bat` một lần để cài đặt, đóng cửa sổ, rồi mở CMD **với quyền admin** trong thư mục và gõ `cai_tu_chay_windows.bat panel` để trang điều khiển tự chạy nền mỗi khi bật máy.
- Mở cổng **8800** trên tường lửa của VPS. Nên chỉ cho IP của bạn truy cập (xem phần Bảo mật).

**Bước 2 — Đăng nhập**: vào `http://IP-VPS:8800` và tạo **mật khẩu mạnh**.

**Bước 3 — Kết nối từng VPS**: trên trang điều khiển, bấm **+ Thêm VPS** và sao chép lệnh tương ứng.
- VPS Ubuntu: chép thư mục lên VPS rồi chạy lệnh `sudo bash install_ubuntu.sh --panel ... --id ... --token ...`. Trạm sẽ chạy nền và tự bật lại khi VPS khởi động lại.
- VPS Windows: chép thư mục và ffmpeg vào `tools`, rồi chạy lệnh `chay_tram.bat --panel ...` một lần. Sau đó đóng cửa sổ và chạy `cai_tu_chay_windows.bat` với quyền admin để trạm tự chạy nền mỗi khi bật máy.

**Bước 4 — (Nên làm) Google API key**: trong dự án Google Cloud của bạn, bật **Google Drive API** và tạo **API key**, rồi dán key vào **⚙ Cài đặt**. Có key thì tải file lớn ổn định hơn và kiểm tra được md5.

**Bước 5 — Thêm luồng.** File trên Drive phải chia sẻ ở chế độ **"Bất kỳ ai có đường liên kết"**.

> Trên Windows, **đóng cửa sổ trạm KHÔNG làm dừng live** vì ffmpeg chạy riêng. Muốn dừng luồng, bấm **Dừng** trên trang điều khiển. Mở lại trạm thì trạm tự nhận lại các luồng đang phát.

## Cập nhật phiên bản
1. Tạo **mã GitHub chỉ-đọc**: loại fine-grained, chỉ chọn kho `long-livestream`, quyền **Contents: Read-only**. Dán mã vào **⚙ Cài đặt → Cập nhật phiên bản**.
2. Tool tự kiểm tra bản mới mỗi 30 phút (hoặc bấm **Kiểm tra bản mới**). Khi có bản mới, đầu trang hiện thông báo kèm danh sách thay đổi.
3. Bấm **Cập nhật tất cả**. Tool làm lần lượt: VPS 1 → kiểm tra các luồng đã live lại → VPS 2 → … → cuối cùng là trang điều khiển. Có thể cập nhật riêng một VPS qua menu **⋯ → Cập nhật VPS này**.
4. Nếu bản mới lỗi trên VPS nào, VPS đó **tự quay về bản cũ** trong khoảng 20 giây đến 2,5 phút, quá trình cập nhật dừng lại và trang điều khiển báo lỗi. Các VPS khác giữ nguyên bản đang chạy.

VPS đang mất kết nối lúc cập nhật sẽ được đánh dấu **"cần cập nhật"**. Khi VPS đó kết nối lại, bạn cập nhật riêng cho nó.

### Dùng làm dự phòng cho OBS
Tạo luồng với **cùng khóa luồng** như OBS và chọn **Cổng dự phòng (backup)**. Khi OBS rớt, YouTube tự chuyển sang luồng từ VPS. Thông số video (độ phân giải, fps, bitrate, codec) **phải giống hệt** OBS thì YouTube mới chuyển đổi đúng.

Muốn gần như không bao giờ rớt: tạo 2 luồng cùng khóa, một luồng **cổng chính** ở VPS A và một luồng **cổng dự phòng** ở VPS B.

## Tự chuẩn hóa file & băng thông (từ v1.2.0)
- Mỗi luồng có ô **"Tự chuẩn hóa file"** (bật sẵn). File chưa chuẩn sẽ được chuyển một lần về H.264 khoảng 6 Mbps, keyframe 2 giây, AAC 320k 48 kHz, độ dài tiếng bằng độ dài hình. Kết quả được lưu lại, các lần phát sau dùng luôn.
- Đổi bitrate mặc định ở **⚙ Cài đặt**, hoặc đặt riêng cho từng luồng. Luồng dự phòng cho OBS thì đặt đúng bitrate của OBS.
- Đặt **băng thông upload** cho từng VPS ở menu **⋯ → Sửa tên / băng thông** để tool cảnh báo khi quá tải và xếp luồng mới vào VPS còn trống.
- Chuẩn hóa có dùng CPU, chạy ở mức ưu tiên thấp. File 1 giờ trên VPS 2 nhân có thể mất từ vài phút đến vài chục phút, tùy độ phức tạp của hình.

## Chuẩn file video nên dùng
- Video **H.264**, âm thanh **AAC 48 kHz** (bản này phát nguyên file, không encode lại).
- Keyframe mỗi **2 giây**.
- Lofi chuyển động chậm: 1080p ở khoảng **4–6 Mbps** là đủ đẹp và tiết kiệm băng thông.
- Nên xuất file sao cho **độ dài âm thanh bằng đúng độ dài hình**. Nếu lệch, điểm nối mỗi lần lặp có thể có một khoảng chồng tiếng rất nhỏ. Giai đoạn 2 sẽ có chức năng chuẩn hóa file để xử lý việc này.

## Bảo mật (quan trọng)
- Bản này dùng **http thường**: mật khẩu đăng nhập đi qua mạng chưa mã hóa. Khóa luồng thì đã được mã hóa riêng.
- Trong lúc chờ Giai đoạn 2 (HTTPS qua Cloudflare Tunnel), hãy **chặn cổng 8800 chỉ cho IP của bạn** trên tường lửa của VPS, và dùng mật khẩu dài.
- Quên mật khẩu: trên VPS đặt trang điều khiển, chạy `python -m long_livestream set-password --data data_panel` (trên Ubuntu dùng `--data /opt/long-livestream/data_panel`).

## Gỡ lỗi nhanh
| Hiện tượng | Cách xử lý |
|---|---|
| VPS báo "thiếu ffmpeg" | Windows: chép ffmpeg vào `tools`. Ubuntu: `sudo apt install ffmpeg` |
| "Link không tải được" | Chia sẻ file ở chế độ "Bất kỳ ai có đường liên kết", hoặc thêm API key |
| "Google Drive tạm khóa tải" | Tool tự thử lại sau 30 phút. Nếu cần gấp, tạo bản sao file trên Drive rồi dùng link mới |
| "File chưa đúng chuẩn" | Xuất lại video H.264 + AAC |
| Luồng rớt liên tục vì "không kết nối được tới YouTube" | Kiểm tra khóa luồng và mạng của VPS |
| Xem log chi tiết | Nút **Log** của từng luồng. Trên VPS: `data_agent/logs/agent.log`; Ubuntu: `journalctl -u long-livestream-agent -f` |

## Giai đoạn tiếp theo
- **Giai đoạn 2**: kiểm tra trạng thái từ phía YouTube API, chuẩn hóa file cho khớp thông số OBS, giới hạn lưu lượng tháng cho từng VPS, HTTPS qua Cloudflare Tunnel, tải file Drive riêng tư.
- **Giai đoạn 3**: đóng gói .exe cho Windows (kèm sẵn ffmpeg).
