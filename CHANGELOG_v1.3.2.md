# Muse Video Parallel Studio v1.3.2 – Sửa tiếp tục chuỗi đang dở

## Lỗi thực tế được chẩn đoán từ log (10/11/2026)
- Tab 3d_10_11 đã có 56/143 MP4 hợp lệ, prompt #057 bị chặn khi Muse dựng lại nhiều thẻ video từ lịch sử chat. Đây là lỗi xác định nguồn kết quả, không phải lỗi FFmpeg.
- Tab videowifi10_11 đã tải #001, trích frame cuối trong 1,1 giây và gửi #002 thành công. Đây là bằng chứng tiến độ tốt trên Chrome khác, **không chứng minh video #002 đã tải**.

## Thay đổi
- Khi **Tiếp tục** một chuỗi có video cũ trên trang Muse, ứng dụng mở và **xác minh chat mới trống** (kể cả khi history cũ chưa tải xong) TRƯỚC khi gửi prompt còn thiếu. Frame cuối của video trước vẫn được tải lên làm ảnh tham chiếu.
- Giữ nguyên mọi MP4 đã hoàn thành và checksum; không biến đổi ID cảnh.
- Nếu chưa cấu hình selector New Chat và app không nhận diện được, dừng đúng tab, ghi lỗi cụ thể; không gửi prompt mới vào lịch sử gây lẫn video.
- Với các cảnh từng có lỗi nhận diện mơ hồ, nút Tiếp tục sẽ yêu cầu xác nhận sau khi bạn đã kiểm tra Muse. Có thể Muse đã làm ra video đó, vì vậy hãy thử tải và gán thủ công trước khi chấp nhận tạo lại.
- Không thay đổi cách tải video của tab mới, cấu hình thư viện chung hoặc dữ liệu Chrome cũ.

## Hướng dẫn khôi phục tab cũ
1. Đóng phiên cũ; sao lưu thư mục `video` gồm `jobs.json` và MP4 trước khi đổi phiên bản.
2. Mở v1.3.2, chọn đúng thư mục nguồn, Quét TXT.
3. Trong **Cài đặt chung**, chọn một lần nút **New Chat (RESET)** trên giao diện Muse nếu app không tự tìm ra.
4. Chọn tab 3d_10_11; kiểm tra trên Muse xem video #057 đã được tạo nhưng chưa tải hay chưa.
5. Nếu đã có MP4 #057, tải/gán vào đúng job trước khi tiếp tục. Nếu chưa có, chọn **TIẾP TỤC + KIỂM TRA FRAME CUỐI**, xác nhận tạo lại.
6. Kiểm tra log `[TIẾP TỤC] ... mở chat Muse MỚI` trước khi prompt #057 được gửi.

**Kiểm thử bằng mock/trình duyệt mô phỏng, chưa được xác nhận trên Muse của bạn.**
