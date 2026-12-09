# v1.3.9 — Sửa nhận diện và tải MP4

- Bỏ qua thay đổi chữ ký tạm thời của liên kết MP4 trong lịch sử. Giữ các tham số nhận diện file và dùng URL đầy đủ để tải.
- Với thẻ video mới đã xác minh, thử nút tải trực tiếp, menu ba chấm và nguồn phát MP4/blob phù hợp. Chỉ lưu file sau khi xác minh MP4.
- Nếu video biến mất trong lần dò lại sau khi đã được phát hiện, kết thúc ở trạng thái cần kiểm tra thay vì coi đó là lỗi tạo video thông thường.
- Khi không phân biệt được bản cuối, vẫn yêu cầu người dùng chọn đúng MP4. Không tự lấy video cũ hoặc tự gửi lại prompt trong luồng tải.
- Báo cáo lỗi ghi đúng phiên bản đang chạy.
