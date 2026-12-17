# Dragut IDE

Gömülü sistemler için geliştirme ortamı. Güncel sürüm [dragut IDE.py](<dragut IDE.py>) dosyasıdır.

## Çalıştırma

Proje klasöründe Python 3 ile aşağıdaki komutları çalıştırın.

```powershell
python -m pip install PyQt6 pyserial
python "dragut IDE.py"
```

## 4.1.1 · 17 Aralık 2026

İlk bağlantıda portu seçin. Port ve hız değişikliği için Stop Monitoring kullanın. Son bağlanılan port hatırlanır. 9600 baud seri bağlantıda ASCII modunda satır numarasıyla başlayan BASIC metinleri için ACK kapalıysa yükleme sırasında otomatik olarak Ready. ve CRLF beklenir (3 saniye). Farklı yanıt veren cihazlarda ACK ayarını elle seçin. Ready. komutun işlendiğini bildirir. Programı LIST ile kontrol edin.

## 4.1.0 · 16 Aralık 2026

- Dosya açma işlemi mevcut çalışmayı ayrı sekmede korur. Kaydetme başarılı olduğunda hedef dosya değiştirilir.
- Boş ve hatalı HEX programları gönderimden önce reddedilir. Otomatik NEW cihazdaki programı siler ve kullanıcı onayı gerektirir. Cihazdaki kodu önceden yedekleyin. Yarıda kalan aktarım otomatik geri alınamaz.
- ACK varsayılan olarak kapalıdır. Otomatik yaZEKA modu dışında bu durumda gönderim cihazın kabulünü doğrulamaz. ACK açıksa NEW dahil her satırın yanıtı beklenir. Varsayılan yanıt Ok veya Ok. ve CRLF satır sonudur. Cihazınıza uygun ACK EOL seçin.
- Bölünmüş UTF-8, TCP kapanışı, iptal, günlük kuyruğu ve gönderim sayacı düzeltildi.
- Windows üzerinde yerel soketle test edildi. Fiziksel seri port ve ESP32 doğrulaması henüz yapılmadı.

Testleri ve Windows derlemesini proje dizininde çalıştırabilirsiniz.

```powershell
python test_dragut.py -v
python -m pip install pyinstaller
python -m PyInstaller --onefile --windowed --name Dragut-IDE-4.1.1 --add-data "dragut.png;." "dragut IDE.py"
```

## Eski sürümler

- [İlk prototipler ve Dragut 5](legacy/)
- [Dragut 6 ve 7 kaynakları ve PyInstaller dosyaları](legacy/Dragut--IDE/)
- [BASIC test programı](<legacy/Dragut--IDE/tests/full test.txt>) ve [eski test günlüğü](legacy/Dragut--IDE/tests/log00.txt)

İki farklı klasördeki aynı adlı `dragut 6.py` dosyaları ayrı sürümlerdir. Eski derleme çıktıları ve çalıştırılabilir dosyalar kaynak arşivine dahil edilmedi.
