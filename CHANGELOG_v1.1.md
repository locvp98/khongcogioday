# Muse Video Parallel Studio v1.1 — sửa TIẾP TỤC và trích frame cuối

- Giữ nguyên Chrome/profile, cấu hình và môi trường Python dùng chung từ v1.0; không cần đăng nhập lại nếu phiên Muse còn hiệu lực.
- Trích frame cuối nhanh hơn: dùng FFmpeg tìm đoạn cuối thay vì luôn giải mã toàn bộ video từ đầu.
- Khi nhấn **↻ TIẾP TỤC + KIỂM TRA FRAME**: giữ các MP4 đã hoàn tất, tìm frame cuối từ video ngay trước prompt còn thiếu. Nếu thiếu hoặc lỗi thì tự trích lại; có sẵn và hợp lệ thì dùng lại.
- Không mở Chrome gửi prompt tiếp theo khi chưa có frame cuối hợp lệ.
- Nếu FFmpeg gặp lỗi, ghi rõ nhật ký, giữ MP4 đã tải, không đánh dấu Chrome/tài khoản Muse là hỏng và có thể tiếp tục sau khi sửa FFmpeg.
- Bảo đảm A.txt và B.txt có bộ frame riêng, không trộn các chuỗi song song.
- Không thay đổi thư mục cache: `%LOCALAPPDATA%\MuseVideoParallelStudio` (riêng video app), runtime `%LOCALAPPDATA%\MuseMediaSharedRuntime` (dùng chung trong video app).

## Kiểm thử
22 bài unittest đạt bằng FFmpeg/MP4 mẫu và trình duyệt mô phỏng. Chưa xác minh trích frame từ video Muse thực trên máy Windows của người dùng.

## Nâng cấp
Dừng ứng dụng v1.0, giải nén ZIP v1.1 vào thư mục mới. Nếu bản trước đã cài thư viện, chỉ cần chạy `mo_phan_mem.bat`, nếu chưa thì chạy `cai_dat.bat` một lần. Giữ nguyên thư mục dự án và các MP4 đã lưu.
