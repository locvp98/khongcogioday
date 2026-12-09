# Muse Video Parallel Studio v1.3.1 – sửa theo log 10/11/2026

## Các lỗi xác nhận từ log do người dùng gửi

- `3d_10_11` / prompt #057: `Có nhiều thẻ video mới`, mặc dù lỗi xuất hiện ngay sau Send; DOM React có thể thay mới nhiều thẻ của những video CŨ.
- `videowifi10_11` / prompt #001: thấy 1 video nhưng nút `...` ở toolbar lân cận, không nằm trong ancestor chỉ chứa `<video>`.
- RESET: trang Muse khôi phục lịch sử và nút New Chat không có nhãn mà selector cũ hỗ trợ.

## Sửa chữa

1. Không coi mọi thẻ video không có marker là video MỚI; đối chiếu cả tổng số thẻ trước/sau Send và nguồn video trước đó. Trường hợp nhiều video mơ hồ phải được theo dõi/ghi chẩn đoán, không fail ngay ở giây 0.
2. Khi chỉ một video MỚI được chứng minh, tìm thêm nút dấu ba chấm hiển thị bên cạnh video (toolbar sibling), kể cả SVG 3 chấm; tránh bấm nút thuộc video khác.
3. Khi không thể xác minh video hay menu Download, không tự động gửi lại prompt đang nghi vấn vì Muse có thể đã tạo thành công.
4. Trạng thái `Đã gửi prompt VIDEO` được ghi nhận SAU khi click Send thành công; tránh thử lại ngay khi đang có kết quả đến muộn.
5. **CÀI ĐẶT CHUNG** có thêm ô `Nút New Chat (RESET)` và nút `Chọn trên trang`: tự nhận diện bổ sung nhãn/icon, cho phép người dùng chọn nút thật trên phiên Muse của mình nếu khác giao diện dự kiến.
6. Giữ nguyên cơ chế một Chrome mỗi tab TXT, frame provenance, chia luồng độc lập, log lỗi và các video đã được lưu.

## Giới hạn

47 bài test trên code và Chromium mô phỏng đã đạt, **chưa kiểm thử được trực tiếp tài khoản Muse thật của người dùng**. Nếu Muse ẩn nút Download sau control khác hoặc DOM không có dấu hiệu duy nhất để ghép clip với prompt, ứng dụng sẽ dừng để kiểm tra thay vì tải nhầm. Log & ảnh gỡ lỗi được lưu trong dự án, KHÔNG tự gửi.

## Cập nhật

- Đóng v1.3 (không xóa profile / video), giải nén v1.3.1 vào thư mục riêng.
- Chạy `mo_phan_mem.bat` với môi trường cài chung hiện có. Không cần cài lại nếu dependencies không đổi.
- Chọn lại dự án gốc, tab TXT đang thiếu; bấm `TIẾP TỤC + KIỂM TRA FRAME CUỐI`.
- Nếu RESET gặp lỗi New Chat: mở Chrome Muse, vào **CÀI ĐẶT CHUNG → Nút New Chat (RESET) → Chọn trên trang**, bấm vào NÚT TẠO CHAT MỚI trên Muse (ứng dụng chỉ ghi nhận nút, không thực hiện click). Bấm `LƯU CÀI ĐẶT CHUNG`, rồi RESET lại.
- Nếu có video mơ hồ: mở ảnh chụp `video/<tên TXT>/can_kiem_tra/video_057/muse_video.png`, đối chiếu video trên Muse trước khi RESET.
