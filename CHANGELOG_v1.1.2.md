# Muse Video Parallel Studio v1.1.2 — Frame extraction recovery

- Trích frame cuối nhanh bằng FFmpeg: chỉ giải mã một đoạn ngắn và đảo chiều frame để xuất đúng frame cuối. Tránh mã hóa PNG liên tục cho tất cả frame như trước.
- Tự thử một số phương pháp dự phòng, nhưng giới hạn thời gian; không đứng im vô hạn.
- Nếu không lấy được frame: giữ nguyên `001.mp4`, tạo `_frames/001_last_frame_error.json` có chi tiết lỗi FFmpeg, hiển thị lỗi và tạm dừng riêng tab. Không gán nhầm frame hoặc tự gửi cảnh 002 thiếu ảnh.
- Nút **TIẾP TỤC + KIỂM TRA FRAME CUỐI** tự trích lại frame thiếu từ MP4 trước đó; chỉ chạy những cảnh chưa hoàn thành.
- Tab hiển thị lời nhắc “CẦN FRAME CUỐI” nếu MP4 trước đã xong nhưng frame kế tiếp thiếu.
- Độc lập hoàn toàn với Muse Batch Image Studio. Dùng lại runtime cài đặt chung và các profile MuseVideoParallelStudio đã có.
- *Chưa thử trên Muse thực tế của người dùng.*
