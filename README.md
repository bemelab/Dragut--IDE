# Dragut IDE

<img src="dragut_1.png" alt="Dragut IDE logo" width="180" align="right">

Gömülü sistemler için geliştirme ortamı. Güncel sürüm [dragut IDE.py](<dragut IDE.py>) dosyasıdır.

![Dragut IDE: BASIC editor above, terminal with LIST and RUN output below](docs/images/main-window.png)

## Çalıştırma

Proje klasöründe Python 3 ile aşağıdaki komutları çalıştırın.

```powershell
python -m pip install PyQt6 pyserial
python "dragut IDE.py"
```

## 4.4.0 · DISASM

yaZEKA BASIC d5662f2 veya DISASM destekli daha yeni kart yazılımı gerekir. Kart Ready. durumundayken DISASM düğmesini ya da Ctrl+Shift+D kısayolunu kullanın. INPUT beklerken göndermeyin, yanıt program girdisi sayılabilir.

Komutlar sekmesi karttaki derlenmiş programın satır numarasını, hex opcode değerini, komut adını ve operandını gösterir. 00 UNKNOWN örtük atamalarda da görülür. Postfix sekmesi oturumun mevcut ifade önbelleğini gösterir. Buradaki indeksler BASIC satır numarası değildir. DISASM ifadeleri hesaplamaz ve editördeki değişiklikleri karta göndermez.

Simülasyon testleri için güncel kaynakla derlenmiş .pio/bridge.exe kullanın. Alternatif köprü dosyasını YAZEKA_BRIDGE ortam değişkeniyle seçebilirsiniz.

## 4.3.0 · Smart Upload ve isteğe bağlı AUTH

**Upload** önce cihazdaki programı doğrular ve değişiklik varsa yedekler. INFO yanıtında PATCH varsa ve değişiklikler tam yüklemeden daha küçükse önce silinen, sonra eklenen ve değişen satırları gönderir. Diğer durumlarda tam aktarım kullanır. PATCH reddedilirse durur. İşlem sonunda CRC32 ve LIST ile tam içerik denetlenir. Yalnızca gönderim kısalır, kartın programı yine bütünüyle okunur.

Açık cihazlarda Login gerekmez. Korumalı cihazda **Login** ile mevcut LocalAuthKey.h dosyasını seçin. Uygulama anahtarı ayarlara yazmaz. Komutlar ve her tekrar ayrı HMAC-SHA256 imzası alır. İmzalı terminalde satır başına tek yazdırılabilir ASCII komutu kullanın. ECHO kapalı kalır. 300 saniyelik hareketsizlikte yeniden Login gerekir. Bağlantıyı kapatmadan önce **Logout** kullanın. Oturum yalnızca komutları doğrular, yanıtları doğrulamaz ve seri hattı şifrelemez.

## 4.2.1 · 17 Aralık 2026

### yaZEKA BASIC 1.21 • Protokol 1

1. Diğer uygulamada seri izlemeyi durdurun. Kart boşta ve INPUT beklemiyorken 9600 baud ile bağlanın. **No reset** işaretli kalsın. Program RAM'de olduğundan kartı yeniden başlatmayın.
2. **INFO/SIZE** ile protokol ve program boyutunu kontrol edin. **CRC32** cihaz özetini gösterir. **ECHO ON/OFF** kalıcı oturum tercihini değiştirir. Diğer işlemler önceki echo durumuna döner.
3. **Download** doğrulanmış programı yeni, kaydedilmemiş sekmeye açar. **Verify** ve **Compare / Diff** cihaz ve editör metnini karşılaştırır. Eksi işareti cihazı, artı işareti editörü gösterir.
4. **Upload** (Ctrl+U) işlem başındaki editör içeriğini kullanır. Aynı programı atlar. Farklıysa öncelikle cihaz programını kaynak dosyanın yanına, adsız sekmelerde kullanıcı dizinindeki Dragut Backups klasörüne tarihli .bak.bas olarak kaydeder. Yedek başarısızsa yazmaz. Başarılı değişim karttaki değişkenleri sıfırlar.
5. Satır numaraları benzersiz, artan ve pozitif olmalıdır. En fazla 1000 satır ve satır başına 512 yazdırılabilir ASCII karakteri desteklenir. Numara ile kaynak arasına tek boşluk koyun. Satır sonunda boşluk bırakmayın.
6. Her çerçeve için numaralı ACK ve Ready. beklenir. Hatalı yanıtlar üç kez daha denenir. Cancel sırasında mevcut yanıtın tamamlanması beklenebilir. UPLOAD END sonrasında iptal veya bağlantı kesintisinde kart programı değişmiş olabilir. Tekrar yüklemeden **Verify** kullanın.

Upload yalnızca Protokol 1 kullanır. Otomatik NEW göndermez. Manuel NEW komutu cihazdaki programı siler. Terminalin ASCII, HEX ve satır sonu ayarları yalnızca elle gönderilen terminal verilerini etkiler.

### Çevrimdışı testler

YAZEKA_ROOT ortam değişkenini .pio/bridge.exe ve .pio/authbridge.exe içeren yaZEKA-BASIC-for-esp32 dizinine ayarlayın. Ardından proje klasöründe python -m unittest -v test_dragut test_protocol1 çalıştırın. Değişken tanımsızsa C++ köprüsü gerektiren testler atlanır. EXE açılış kontrolü için --self-test kullanın.


## Windows EXE oluşturma

```powershell
python -m pip install pyinstaller
python -m PyInstaller --onefile --windowed --name Dragut-IDE-4.4.0 --add-data "dragut.png;." "dragut IDE.py"
```

## Eski sürümler

- [İlk prototipler ve Dragut 5](legacy/)
- [Dragut 6 ve 7 kaynakları ve PyInstaller dosyaları](legacy/Dragut--IDE/)
- [BASIC test programı](<legacy/Dragut--IDE/tests/full test.txt>) ve [eski test günlüğü](legacy/Dragut--IDE/tests/log00.txt)

İki farklı klasördeki aynı adlı `dragut 6.py` dosyaları ayrı sürümlerdir. Eski derleme çıktıları ve çalıştırılabilir dosyalar kaynak arşivine dahil edilmedi.
