# Muse Video Parallel Studio v1.3.39 — TỐI ƯU ĐỘ TRỄ GIAO DIỆN

Có thể thêm không giới hạn tài khoản Muse. Nút **+ Thêm TK & mở Chrome** tạo tài khoản mới rồi mở Chrome riêng để đăng nhập. Nhãn `Muse 3 | acc_03` được ghim đầu tiêu đề tab Muse và đặt làm tên profile Chrome để nhận diện cửa sổ. Sau khi tab chạy xong, app kiểm tra số MP4 hợp lệ so với số prompt, chỉ chạy lại các cảnh còn thiếu/lỗi thêm một lượt và lưu lại kết quả. MP4 hợp lệ đã xong được giữ nguyên. Chọn tài khoản chính và **Dự phòng** cho từng tab trên PC hoặc APK trước khi chạy. Tab có dự phòng chạy theo thứ tự cảnh để có frame cuối từ MP4 đã xác minh. Cảnh chưa xong sau 20 phút sẽ được gửi sang tài khoản còn lại sau khi Chrome cũ đã đóng. Mỗi cảnh được chuyển tối đa hai lần, rồi dừng ở **Cần kiểm tra** nếu vẫn thiếu MP4.

Khi chạy nhiều tài khoản cùng tab, app chỉ loại tài khoản nếu Chrome chưa mở, Muse đang ở trang đăng nhập, hoặc ô prompt không hiển thị/không cho nhập. Kiểm tra sẵn sàng không còn click thử vào ô prompt để tránh loại nhầm Chrome đang bị cửa sổ khác che.

Máy chủ điều khiển tự bật khi mở app PC trên cổng cố định. Lần đầu, bấm **Sao chép liên kết**, dán vào APK Muse Remote và bấm **Kết nối**. APK ghi nhớ liên kết; những lần sau tự kết nối và tự thử lại nếu PC đang khởi động. Điện thoại và PC cần cùng Wi-Fi. Nếu Windows hỏi quyền tường lửa, cho phép trên mạng Riêng tư.

Trên điện thoại có thể xem trạng thái các tab, chọn tài khoản, chạy, tạm dừng, tiếp tục hoặc dừng tất cả. Các bước cần xác nhận trước khi tạo lại cảnh lỗi vẫn hiển thị trên PC. Nếu IP nội bộ của PC thay đổi, ghép nối lại bằng liên kết mới trong mục **Đổi liên kết PC** của APK.

Trong từng tab, chọn tài khoản Muse rồi bấm **Gửi prompt** để mở khung nhập. Bấm **Gửi** sẽ nhập nội dung vào ô prompt và nhấn nút gửi trên Chrome Muse của tài khoản đó; **Thoát** đóng khung nhập. Có thể gửi ngay vào chat đang mở cả khi tài khoản đang chạy tự động. Muse có thể khóa nút gửi khi đang xử lý.

Đóng bản đang chạy, giải nén ZIP vào thư mục mới, mở `mo_phan_mem.bat` rồi chọn lại thư mục dự án cũ. Nếu máy chưa có runtime chung, chạy `cai_dat.bat` một lần trước khi mở. Không xóa dữ liệu dự án hay hồ sơ Chrome.

Với cảnh đã tạo trước khi cập nhật, nếu đúng video vẫn có trong chat Muse, tải MP4 rồi dùng **GÁN MP4 ĐÃ TẢI · ĐÚNG CẢNH** trước khi tiếp tục.

App chờ Muse hoàn tất rồi lấy MP4 từ link hoặc nguồn phát của đúng video, kể cả nguồn không có đuôi `.mp4`. Nếu nguồn phát không cho lấy file, app tự dùng nút tải hoặc menu của video. Tải và gán thủ công là phương án cuối khi các cách tự động thất bại hoặc chưa xác định được video đúng cảnh.

Khi đóng Chrome của một tài khoản, trạng thái tài khoản về **Trống** và tài khoản xuất hiện lại trong danh sách chọn. Nếu đang tạo video, tab dừng ở cảnh hiện tại để bạn chọn tài khoản rồi tiếp tục.

---

# Muse Video Parallel Studio v1.3.8 — TỐI ƯU TẢI MP4 AN TOÀN

**Nâng cấp từ v1.3.7 (giữ nguyên chọn tài khoản từng tab, Pause ngay, chuyển frame, quét TXT khi đang chạy):**

- Ba đường tải video qua **Download trên Chrome**, **URL Muse** và **`blob:`** đều dùng một bước kiểm tra MP4 trước khi công nhận hoàn thành. Kiểm tra các atom `ftyp`/`moov`/`mdat` và dùng FFmpeg thử giải mã frame ở cuối clip, kể cả prompt không yêu cầu thời lượng cụ thể.
- **Không ghi đè** `001.mp4`, `002.mp4`... đã có, kể cả file cũ bị lỗi. File tải dở chỉ ghi dưới tên `.incomplete.mp4` và bị dọn nếu không vượt qua xác minh. Khi gặp file trùng tên, dừng để người dùng kiểm tra, không tự xóa video cũ.
- **Pause ngắt ngay** cả khi đang tải qua URL hoặc xử lý `blob:`. Có kiểm tra cờ Pause ngay trước khi công bố file hoàn chỉnh, ngăn luồng xác minh còn chạy sau Pause tự ghi MP4.
- Đường tải URL kiểm tra kích thước `Content-Length` (khi server cung cấp), giới hạn 800 MB, giải phóng dữ liệu phản hồi và cho phép ngắt khi đang đọc/ghi file lớn.
- Tự động tải MP4 từ một cảnh **không lưu thêm bản sao** vào `tai_thu_cong` qua listener Chrome. File người dùng chủ động tải vẫn được giữ riêng, kiểm tra tính toàn vẹn nếu là MP4 và không ghi đè tên đã có.
- Sửa cách nhận biết **prompt VIDEO đã gửi** khi chạy song song. Nếu Muse đã nhận prompt nhưng app chưa nhận được kết quả rõ ràng thì không tự coi đây là cảnh chưa gửi rồi phát lệnh lặp.
- Nếu Muse đã trả video nhưng tải thất bại, tiếp tục thử tải từ **cùng kết quả Muse tối đa 3 lần, KHÔNG gửi lại prompt**. Không thể xác minh thì báo cần kiểm tra/tải thủ công và **GÁN MP4 ĐÃ TẢI**.

**Cập nhật:** thoát ứng dụng v1.3.7, giải nén ZIP v1.3.8 ra một thư mục mới, chạy `mo_phan_mem.bat` và chọn đúng **thư mục dự án trước đó**. **Không xóa Chrome profiles, TXT, MP4, frame hoặc `jobs.json`**. Cần cài FFmpeg qua `cai_dat.bat` nếu máy chưa có FFmpeg của phiên bản trước. Các MP4 lưu bằng bản cũ vẫn được giữ nguyên; không tự thay đổi video cũ.

**Giới hạn:** kiểm thử cục bộ bằng dữ liệu MP4 thực do FFmpeg sinh và các giả lập Playwright. Chưa thử trực tiếp trên tài khoản Muse/Windows thật; một số luồng của trình tải Muse có thể thay đổi mà không báo trước. Nếu xảy ra lỗi, giữ nguyên dự án và dùng nút **XUẤT LOG LỖI**.

Xem `CHANGELOG_v1.3.8.md` và `TEST_REPORT_v1.3.8.txt`.

---

# Muse Video Parallel Studio v1.3.7 — CHỌN TÀI KHOẢN TỪNG TAB + PAUSE NGAY

**Mới:** mỗi tab TXT có dropdown tài khoản (để trống mặc định) và nút **⏸ PAUSE** bên cạnh. Chỉ tài khoản chưa mở và chưa bị tab khác giữ mới được chọn. Khi bấm PAUSE, app ngắt ngay luồng tự động, không chờ video hiện tại được render xong. Sau đó chọn tài khoản Muse khác chưa mở và bấm **▶ TIẾP TỤC** tại chính vị trí nút Pause để tải frame cuối từ MP4 hoàn thành gần nhất lên tài khoản mới và tiếp tục cảnh còn thiếu.

**Cập nhật từ 1.3.6:** đóng phần mềm cũ, giải nén ZIP v1.3.7 ra thư mục mới rồi mở bằng `mo_phan_mem.bat`. Giữ nguyên thư mục dự án, MP4, frame, jobs.json và Chrome profiles hiện có. Không cần cài lại thư viện chung nếu runtime đã sẵn sàng. **Pause chỉ ngắt phần mềm: yêu cầu Muse đã gửi có thể vẫn chạy ở máy chủ.** Nếu chưa có MP4 được xác minh, không có frame để chuyển. Xem `CHANGELOG_v1.3.7.md` và `TEST_REPORT_v1.3.7.txt`.

---

# Muse Video Parallel Studio v1.3.6 — TỰ CỨU VIDEO ĐÃ TRẢ

**Khắc phục trường hợp Muse đã trả video nhưng phần mềm vẫn đang tìm/tải MP4.** Bản này nhận diện khi video mới thay thế video cũ ngay trong cùng player, phát hiện link MP4 mới ở vị trí khác trong trang và thử tải lại tối đa 3 lần **mà không gửi trùng prompt**. Nếu không xác minh được video của đúng cảnh, phần mềm dừng an toàn để bạn tải thủ công và dùng nút **GÁN MP4 ĐÃ TẢI · ĐÚNG CẢNH**.

**Nâng cấp từ 1.3.5:** đóng bản cũ; giải nén ZIP mới vào thư mục riêng; chạy `mo_phan_mem.bat`; chọn lại đúng thư mục dự án đã làm dở và **Quét TXT**, rồi bấm **TIẾP TỤC + KIỂM TRA FRAME CUỐI**. Không xóa `video`, `jobs.json`, `_frames`, Chrome profile hoặc cache. Bộ thư viện chung giữ nguyên.

**Nếu vẫn bị kẹt:** chọn tab lỗi → **XUẤT LOG LỖI**. Các dấu vết chi tiết được lưu ở `video/<ten_tab>/can_kiem_tra/video_<so_canh>/debug_video.json`; nếu muốn gửi ảnh chụp `muse_video.png`, hãy kiểm tra dữ liệu riêng tư trong ảnh trước.

Đọc thay đổi chi tiết trong `CHANGELOG_v1.3.6.md`. Đây là bản đã kiểm thử trên trình duyệt mô phỏng, chưa kiểm thử trực tiếp trên tài khoản Muse của bạn.

---

# Muse Video Parallel Studio v1.3.5 — TIẾP TỤC/RESET không cần New Chat

**Đã bỏ điều kiện bắt buộc tạo hội thoại Muse mới** khi Tiếp tục hoặc RESET. Trong bản trước, điều kiện này chặn cảnh #057 dù 056.mp4 và frame cuối đều có sẵn.

## Cách chạy tiếp công việc cũ

1. Đóng app cũ, giải nén bản 1.3.5 ra thư mục mới; mở bằng `mo_phan_mem.bat` (giữ nguyên môi trường thư viện chung).
2. Chọn đúng thư mục dự án cũ, nhấn **Quét TXT**.
3. Chọn tab đang dở và nhấn **TIẾP TỤC + KIỂM TRA FRAME CUỐI**.
4. App sẽ kiểm tra video/frame cuối đã lưu, giữ nguyên tất cả MP4 hợp lệ và nhập prompt kế tiếp **ngay trong chat Muse đang mở**, không cần chọn nút New Chat.
5. Nếu tab `3d_10_11` có 56/143 video đã xong, app gửi tiếp #057 với frame cuối #056. Nếu tab `videowifi10_11` có 14/162 video đã xong, app gửi #015 với frame cuối #014.

## RESET riêng từng tab

Nút RESET vẫn yêu cầu xác nhận (mặc định hủy). Khi xác nhận, app hủy chờ, giữ MP4 hoàn thành, kiểm tra frame và gửi lại đúng prompt chưa hoàn thành trong chat hiện tại; không cần tạo Side chat hoặc Main chat mới.

**Giới hạn quan trọng:** nếu một video cũ được Muse trả **rất muộn** sau khi app đã gửi lại prompt, nó có thể xuất hiện lẫn với kết quả mới trong cùng lịch sử. App chỉ lấy kết quả có bằng chứng mới sau lần gửi; nếu vẫn mơ hồ, sẽ yêu cầu kiểm tra, không tự gán sai hoặc gửi lặp vô hạn. Khi video còn thiếu đã có trên Muse, nên tải thủ công và chọn **GÁN MP4 ĐÃ TẢI · ĐÚNG CẢNH** trước khi gửi lại để tránh tạo trùng.

Không cần xóa profile Chrome, cache, jobs.json, thư mục video hoặc cài lại thư viện. Môi trường mô phỏng đã kiểm thử; chưa xác nhận trên Muse thật.

---
# BẢN v1.3.3 — SỬA TIẾP TỤC, DUYỆT MP4 ĐÚNG CẢNH

Xem `CHANGELOG_v1.3.3.md` để biết cách cứu video đã tạo và tiếp tục cảnh từ MP4/frame cuối mà không tạo lại.

# BẢN v1.3.2 – SỬA KHÔI PHỤC VIDEO ĐANG DỞ

Xem `CHANGELOG_v1.3.2.md` trước khi bấm Tiếp tục.

# BẢN v1.3.1 – FIX TỪ LOG THỰC TẾ

Xem `CHANGELOG_v1.3.1.md` để biết các lỗi cũ đã xử lý. Chức năng New Chat không còn bắt buộc trong v1.3.5.

# MUSE VIDEO PARALLEL STUDIO v1.2 — WINDOWS

Phần mềm **chỉ tạo VIDEO MP4**, độc lập với **Muse Batch Image Studio**. Mỗi file TXT có một tab riêng trong ứng dụng. Mỗi tab đang chạy chiếm chính xác **một tài khoản Muse và một cửa sổ Chrome/profile riêng**; nhiều file TXT được tạo song song.

## MỚI v1.2: Tải MP4 từ dấu ba chấm và nút RESET ở mỗi tab

**Nếu trên Muse đã hiện video mà ứng dụng vẫn báo “Đang tìm MP4”:** bản v1.2 thử tải qua URL/blob, sau đó thử mở menu **More / ... → Download** gắn với đúng phản hồi video MỚI. App xác minh MP4 trước khi lưu và lấy frame cuối. Tải bằng menu cần một nút More/Download nhận diện rõ ràng; không click nút Download chung của lịch sử chat.

**Nếu bị kẹt:** trong tab `A.txt` hay `B.txt`, nhấn nút CAM **RESET TAB · KIỂM TRA FRAME & TẠO LẠI CẢNH ĐANG KẸT** (không phải nút Tiếp tục toàn cục). Hộp thoại xác nhận mặc định **Không**. Sau khi xác nhận, app hủy chờ của đúng Chrome, giữ nguyên MP4 đã hoàn thành, kiểm tra `jobs.json`, hash MP4, frame cuối và nguồn frame. Thiếu frame thì tự trích lại từ MP4 đúng. Cuối cùng app dùng chat đang mở, ghi nhận mốc trước Send và gửi lại prompt **chưa hoàn thành**. Nếu còn Chrome khác đang rảnh, các tab khác vẫn chạy độc lập.

**Không tạo lại cảnh đã xác nhận:** ví dụ đã có `A/001.mp4` và đang kẹt ở cảnh #002, RESET chỉ làm #002. Nếu video #002 đã xuất hiện trên Muse nhưng chưa được tải/xác nhận, RESET có thể tạo bản #002 thứ hai trên Muse; bạn nên tự tải lại video cũ khi muốn tránh tốn hạn mức.

Mỗi frame nối cảnh có thêm tệp `A/_frames/001_last.provenance.json` để xác minh frame thuộc đúng checksum của `001.mp4`. Khi cập nhật từ bản cũ, frame không có provenance có thể được trích lại **một lần**; video nguồn không bị xóa.

Khi Muse thay đổi DOM hoặc video chỉ phát bằng giao thức không thể tải thành MP4, phần mềm có thể vẫn báo lỗi. Hãy gửi ảnh menu, nhật ký và `can_kiem_tra/video_<số>/debug_video.json` (không gửi thông tin đăng nhập).

---

## 1) Cài đặt CHUNG một lần

1. Cài Python 3.10+ và Google Chrome trên Windows.
2. Giải nén ZIP vào một thư mục tùy chọn.
3. Nhấp đúp `mo_phan_mem.bat` để mở ứng dụng. Lần đầu cần Internet để cài thư viện vào `%LOCALAPPDATA%\MuseMediaSharedRuntime\venv` và tải Chromium nếu chưa có Google Chrome.
4. Khi cập nhật lên bản có thay đổi thư viện, chạy `cai_dat.bat` để cập nhật thư viện trong môi trường dùng chung, sau đó mở lại `mo_phan_mem.bat`.

**Lưu ý về việc dùng chung:** Một bộ thư viện và **một tab CÀI ĐẶT CHUNG** áp dụng cho toàn bộ các tab VIDEO. App tạo ảnh cũ hiện vẫn dùng môi trường riêng; bộ cài mới không tự động sửa app cũ.

## 2) Dữ liệu tách biệt 100% với phần mềm tạo ẢNH trước đây

```
%LOCALAPPDATA%\MuseVideoParallelStudio\
    settings.json
    profiles\acc_01\
    profiles\acc_02\
    tai_thu_cong\acc_01\

%LOCALAPPDATA%\MuseMediaSharedRuntime\venv\  # chỉ chứa THƯ VIỆN, không chứa cookie

%USERPROFILE%\MuseVideoParallelProjects\Batch_01\
    .MuseVideoParallelStudio.project.json
    promt_video\
        A.txt
        B.txt
    reference_video\
        A\001.png            # không bắt buộc
        B\001.png            # không bắt buộc
    video\
        A\001.mp4
        A\002.mp4
        A\_frames\001_last.png
        B\001.mp4
        B\002.mp4
        B\_frames\001_last.png
```

App **không đọc** `%LOCALAPPDATA%\MuseBatchStudio\profiles` hay thiết lập của ứng dụng cũ. Vì vậy **phải đăng nhập lại Muse một lần** trong Chrome của app video mới. Để tránh xung đột lịch sử, không dùng thư mục nguồn chứa jobs.json của phần mềm video/ảnh cũ. Copy các file TXT sang dự án mới như trên.

**Đừng xóa** thư mục `profiles` nếu muốn giữ phiên đăng nhập. Xóa tài khoản khỏi danh sách yêu cầu hộp thoại xác nhận (mặc định Không), giữ nguyên MP4 và Chrome profile trên đĩa.

## 3) Đầu vào TXT

Trong `promt_video`, tạo `A.txt`, `B.txt`, `C.txt`… Mỗi prompt video cách nhau bằng **một dòng trống**:

```text
Scene A01: the camera slowly pans...

Scene A02: the camera moves closer...
```

Một TXT = **một tab** (ví dụ `A` và `B`). Khi bấm **CHẠY CÁC TAB SONG SONG**:

- **v1.3.7:** Từng tab có dropdown **TÀI KHOẢN CHẠY TAB** (ban đầu trống). Chọn tài khoản riêng cho `A.txt`, `B.txt` trước khi nhấn Chạy. Hai tab không thể đặt trước/chạy trùng một tài khoản; dropdown chỉ cho chọn tài khoản còn bật, chưa mở và chưa bị tab khác giữ.
- Nếu bật **NỐI CẢNH**, trong tab A: `A1 → A2 → A3` tuần tự; trong tab B: `B1 → B2 → B3` tuần tự. **Frame không truyền từ A sang B.**
- Nếu tắt **Nối cảnh** trong một tab, app không trích/xuất frame PNG cuối từ video; chỉ kiểm tra tính toàn vẹn MP4 để bảo đảm file tải đủ.
- Hai tab A và B chạy **đồng thời**, độc lập. Nếu có 5 TXT nhưng 2 tài khoản, chỉ 2 TXT chạy; khi một tài khoản xong sẽ tự nhận TXT đang chờ.
- Mỗi lần có TXT mới, nhấn **QUÉT TXT** để tạo tab. Khi một tab hoàn tất, app cũng tự quét lại và tự phân phối TXT mới nếu chế độ chạy toàn bộ đang bật.
- Các tab đã xong không tự tải lại toàn bộ ảnh preview. Màn hình đang xem chỉ vẽ lại khi dữ liệu thay đổi.
- Khi một chuỗi nối cảnh thiếu MP4 hoặc frame cuối, **tab đó dừng an toàn**, không dùng frame của tab khác. Tab khác tiếp tục chạy.

## 4) Tài khoản Muse

1. Vào **CÀI ĐẶT CHUNG MỌI TAB** → **+ Thêm tài khoản** (nếu cần).
2. Chọn mỗi tài khoản → **MỞ CHROME / ĐĂNG NHẬP**. Đăng nhập Muse trên cửa sổ được mở. Mỗi tài khoản có **Chrome riêng** và cache riêng.
3. Thiết lập đúng ô prompt và nút Send một lần ở **MUSE – MỘT BỘ SELECTOR DÙNG CHUNG**, có nút **Chọn trên trang**.
4. Chọn chế độ tạo video trong mỗi Chrome nếu Muse cần thao tác đó.
5. **LƯU CÀI ĐẶT CHUNG**. Cài đặt chung: URL Muse, selectors, ảnh khởi đầu, chờ video (mặc định 1.800 giây), nghỉ giữa video trong mỗi tài khoản (mặc định 15 giây). Nối cảnh được chọn riêng cho từng tab.
6. Có thể bổ sung tài khoản khi tab khác đang chạy; sau khi đăng nhập, dùng **Nhận thêm TXT khi đã đăng nhập** để giao các TXT còn chờ. Không thay selector khi Chrome đang tạo video.

## 5) Ảnh tham chiếu + NỐI CẢNH

Trong mỗi tab, **Nối cảnh** được bật mặc định. Có thể tắt riêng cho tab đó; các tab khác không đổi.

- Có thể bỏ trống **Ảnh khởi đầu**: prompt đầu tiên tạo video bằng văn bản.
- Hoặc dùng chung một ảnh khởi đầu cho **mỗi chuỗi/tab** qua ô Chọn ảnh.
- Hoặc đặt ảnh riêng cho cảnh đầu theo tên: `reference_video/A/001.png`, `reference_video/B/001.png`; ảnh riêng ưu tiên trước ảnh khởi đầu chung.
- Trong cùng tab: mỗi video chỉ bắt đầu sau khi MP4 trước đã được xác minh và trích **frame cuối thực** bằng FFmpeg; không lấy thumbnail. Frame này được tải lên Muse với prompt tiếp theo.
- Khi tắt NỐI CẢNH, các prompt trong cùng TXT tạo video độc lập, vẫn giữ 1 Chrome cho mỗi tab; có thể đặt ảnh `001.png`, `002.png`... riêng trong `reference_video/A/`.

**Không tự đổi chế độ Nối cảnh cho một thư mục output đã có MP4 của chế độ khác.** Ngoại lệ duy nhất: khi người dùng nhấn PAUSE rồi chọn tài khoản mới và nhấn TIẾP TỤC, app chủ động lấy frame cuối MP4 hợp lệ đã lưu để bắt đầu nối cảnh trên tài khoản mới; trạng thái chuyển được ghi lại trong jobs.json để lần tiếp tục sau vẫn an toàn.

## 6) Nút điều khiển

- **CHẠY CÁC TAB SONG SONG:** chỉ chạy những TXT đã được chọn tài khoản riêng trong dropdown; không tự phân tài khoản trống.
- **⏸ PAUSE (ngay trong từng tab):** ngắt luồng tự động của tab **ngay**, không chờ Muse render video đang xử lý xong. Chrome cũ vẫn mở để người dùng đối chiếu; tài khoản này không còn được chọn cho tab khác trong phiên vì đã mở. Dropdown của tab đang PAUSE tự trở về **trống**.
- **▶ TIẾP TỤC (cùng vị trí nút PAUSE):** chọn tài khoản **chưa mở** khác, rồi nhấn lại nút. App dùng frame cuối của **MP4 đã lưu và xác minh gần nhất** để đính kèm lên Muse mới và tiếp tục từ cảnh chưa hoàn thành; không ghi đè những MP4 đã hoàn thành. Nếu PAUSE khi cảnh đầu tiên chưa có MP4 thì chưa có frame để chuyển, app bắt đầu lại từ cảnh đầu tiên trên tài khoản mới.
- **Lưu ý:** Pause ngắt phần mềm, **không thể thu hồi lệnh tạo video đã gửi tới máy chủ Muse**. Cảnh đang dở trên tài khoản cũ vẫn có thể hoàn thành sau đó, nhưng không được tự gán vào kết quả tab mới. Hãy kiểm tra/tải/gán MP4 thủ công nếu cần tránh tạo trùng và tiết kiệm lượt Muse.
- **Chạy tab đang chọn:** chỉ gửi tab hiện tại vào một Chrome đang rảnh.
- **↻ TIẾP TỤC + KIỂM TRA FRAME:** giữ nguyên những MP4 đã xác minh. Nếu đã có `001.mp4` nhưng thiếu `video/A/_frames/001_last.png`, tự trích frame cuối từ `001.mp4` trước khi gửi prompt #002; các TXT còn lại tiếp tục độc lập. Nếu frame đã có, còn hợp lệ và không cũ hơn MP4, dùng lại ngay. Nếu frame hỏng/cũ thì tự tạo lại. Trích frame lỗi thì báo rõ và dừng riêng tab đó, **không tạo lại MP4 đã hoàn thành**.
- **■ Dừng tất cả:** gửi yêu cầu dừng an toàn đến các worker; không xóa tiến độ.
- **Mở VIDEO:** mở thư mục chứa MP4.
- **Quét TXT:** thêm tab chưa có; tab của TXT đã xong giữ lại trong phiên hiện tại ngay cả khi TXT bị xóa khỏi thư mục; sẽ không tự chạy nếu không có TXT.

## 7) Tự khôi phục & giới hạn

Hàng đợi ghi `jobs.json`, `jobs.recovery.json`, `jobs.csv` và MP4 theo ID `001.mp4`... Nếu trình duyệt có kết quả đến muộn hoặc kết quả không xác định, **không được tự gán video cho prompt khác**. Worker có thể thử mở Chrome sạch sau 5 phút khi chuỗi còn việc; lỗi CAPTCHA/hạn mức cần bạn xử lý thủ công.

**Quan trọng:** Phần mềm/luồng trình duyệt đã chạy qua các kiểm thử mô phỏng, **chưa được xác nhận 100% trên Muse thực tế của bạn**. Với tài khoản mới, hãy chạy thử mỗi tab 2 prompt trước. Muse có thể đổi giao diện tải video, và phần mềm sẽ từ chối lưu video sai hoặc không rõ nguồn thay vì đoán.

## 8) Kiểm thử

Trong thư mục phần mềm:

```
%LOCALAPPDATA%\MuseMediaSharedRuntime\venv\Scripts\python.exe -m unittest -v tests.test_parallel_app tests.test_video_chain_regression
```

Phần mềm **không tải/mua tài khoản, không vượt hạn mức và không tự xử lý CAPTCHA**.

## 9) v1.1 — sửa thời gian trích frame và nút TIẾP TỤC

Khi Muse tạo xong `001.mp4` nhưng cảnh 002 không bắt đầu:

1. Chọn tab `A.txt` có video 001 hoàn thành, prompt 002 chưa xong.
2. Bấm **↻ TIẾP TỤC + KIỂM TRA FRAME** và xác nhận.
3. Trước khi mở Chrome và gửi prompt 002, chương trình kiểm tra `video/A/_frames/001_last.png`.
   - Frame có và hợp lệ: dùng lại, không trích lại.
   - Chưa có, bị hỏng hoặc cũ hơn MP4: dùng FFmpeg giải mã đoạn cuối và lưu frame mới.
   - Trích thất bại: giữ nguyên 001.mp4, ghi lỗi `Không thể lấy frame cuối`; chỉ tab A tạm ngưng.
4. Khi `001_last.png` sẵn sàng, Chrome gửi prompt 002 cùng frame đó; không tạo lại 001.mp4.

Thao tác trích frame chạy ở luồng phụ, không khóa giao diện hoặc những TXT khác. FFmpeg thử tìm kiếm trong đoạn 0,75 giây cuối, rồi 3 giây cuối nếu cần; chỉ fallback đọc đầy đủ khi không thể lấy frame bằng tìm kiếm. Một số MP4 không hỗ trợ seek hoặc có dữ liệu lỗi vẫn có thể mất nhiều thời gian hơn. **Đã kiểm tra trên MP4 mẫu, chưa xác nhận trên Muse thực tế của bạn.**

**Dữ liệu riêng:** vẫn sử dụng `%LOCALAPPDATA%\MuseVideoParallelStudio` cho Chrome/cache riêng và `%LOCALAPPDATA%\MuseMediaSharedRuntime\venv` cho thư viện dùng chung. Không xóa các thư mục `video/`, `_frames/`, `jobs.json` của dự án khi nâng cấp. Thông thường chỉ cần giải nén bản mới và chạy `mo_phan_mem.bat` vì thư viện giữ nguyên.


## Nút TIẾP TỤC trong v1.1.1
- Nút màu xanh lá **↻ TIẾP TỤC + KIỂM TRA FRAME CUỐI** nằm trong tab **THƯ MỤC & CÁC TAB VIDEO**, hàng riêng ngay dưới các nút Chạy/Dừng.
- Chọn tab TXT muốn khôi phục trước khi bấm. App giữ MP4 hoàn thành và trích lại frame cuối bị thiếu trước khi xử lý prompt kế tiếp.
- Bản này sửa vị trí hiển thị nút, không thay đổi tài khoản/cache, runtime chung hoặc các thuật toán render.


## v1.1.2: Sau khi có MP4 nhưng prompt kế tiếp chưa chạy

1. Mở đúng tab TXT và kiểm tra trạng thái. Nếu thấy “CẦN FRAME CUỐI”, video trước đã lưu nhưng frame còn thiếu.
2. Nhấn **TIẾP TỤC + KIỂM TRA FRAME CUỐI** khi tab không còn chạy.
3. App dùng FFmpeg để trích lại `_frames/001_last.png` từ `001.mp4`, sau đó mới upload lên Muse cùng prompt #002. Không tạo lại 001.mp4.
4. Nếu vẫn thất bại, mở `video/<TXT>/_frames/001_last_frame_error.json` để xem nguyên nhân thực tế của FFmpeg; có thể gửi nội dung file này để chẩn đoán.
5. Thư mục MP4 và Chrome profile được giữ nguyên. Không cần chạy cai_dat.bat lại nếu môi trường video đã cài đầy đủ thư viện.


## Xuất LOG lỗi để gửi phân tích (v1.3)

- Khi video đã hiện trên Muse nhưng app vẫn chờ/tải lỗi/không lấy được frame hoặc RESET không gửi lại prompt, **không xóa thư mục video**.
- Bấm **XUẤT LOG LỖI** trên màn hình **THƯ MỤC & CÁC TAB VIDEO** hoặc trong **CÀI ĐẶT CHUNG**. Chọn nơi lưu file `.txt` rồi gửi file này để phân tích.
- Bạn vẫn có thể xuất log trong khi một tab đang treo; báo cáo sẽ cho biết tab, Chrome, prompt ID và bước thực hiện gần nhất.
- Nếu app đã thoát đột ngột, mở thư mục `%LOCALAPPDATA%\MuseVideoParallelStudio\logs\` để tìm file `session_*.log` và `errors_*.log` theo giờ xảy ra lỗi.
- Không gửi thư mục `profiles` của Chrome, cookie, mật khẩu. Hãy đọc lại file TXT trước khi gửi; app cố gắng che dữ liệu nhạy cảm nhưng không thể bảo đảm che hết mọi thứ trong thông báo lỗi từ website.
