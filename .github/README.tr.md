<a name="top"></a>

<div align="center">

<img src="../resources/images/KiCAD-MCP-Server_only_css.svg" alt="KiCAD-MCP-Server Logo" height="240" />

# KiCAD MCP Server

[🇺🇸 **English** (EN)](README.md) &nbsp;•&nbsp; [🇩🇪 **Deutsch** (DE)](README.de.md) &nbsp;•&nbsp; [🇨🇳 **中文** (ZH)](README.zh.md) &nbsp;•&nbsp; [🇹🇷 **Türkçe** (TR)](#)

[![License](https://img.shields.io/badge/license-MIT-blue.svg)](../LICENSE)
[![Platform](https://img.shields.io/badge/platform-Windows%20%7C%20Linux%20%7C%20macOS-lightgrey.svg)](../docs/PLATFORM_GUIDE.md)
[![KiCAD](https://img.shields.io/badge/KiCAD-9.0+-green.svg)](https://www.kicad.org/)
[![Stars](https://img.shields.io/github/stars/mixelpixx/KiCAD-MCP-Server.svg)](https://github.com/mixelpixx/KiCAD-MCP-Server/stargazers)
[![Discussions](https://img.shields.io/badge/community-Discussions-orange.svg)](https://github.com/mixelpixx/KiCAD-MCP-Server/discussions)

</div>

> **Konnect'in yeni adı Konnect-EDA.** [Konnect-EDA](https://github.com/Orchis-ai-LLC/Konnect-EDA)
> bu projeden doğdu: Orchis.ai'nin geliştirdiği yerel bir KiCad 10 eklentisi. **Öğrenciler,
> hobiciler ve bireysel geliştiriciler için 1.0'dan sonra da ücretsiz.** Ticari lisans yalnızca
> şirketler için gerekiyor. Ayrıntılar: [konnect-eda.orchis.ai](https://konnect-eda.orchis.ai).
> KiCAD MCP Server açık kaynak (MIT) kalıyor ve bakımı sürüyor.

#

**KiCAD MCP Server**, Claude gibi yapay zekâ asistanlarının PCB tasarım otomasyonu için KiCAD ile çalışmasını sağlayan bir Model Context Protocol (MCP) sunucusudur. MCP 2025-06-18 belirtimi üzerine kuruludur; akıllı PCB tasarım iş akışları için kapsamlı araç şemaları ve gerçek zamanlı proje durumu erişimi sunar.

### Doğal dille PCB tasarlayın

Ne yapmak istediğinizi anlatın, EDA işini yapay zekâ üstlensin. Bileşen yerleştirme, özel sembol ve footprint oluşturma, bağlantıları yönlendirme, denetimleri çalıştırma ve üretim dosyalarını dışa aktarma: hepsi yapay zekâ asistanınızla konuşarak.

### Bugün neler yapabiliyor

- Proje kurulumu, şema düzenleme, bileşen yerleştirme, yönlendirme, DRC/ERC, dışa aktarma
- **Özel sembol ve footprint üretimi** — standart KiCAD kütüphanesinde bulunmayan modüller için
- **Kişisel kütüphane yönetimi** — bir kez oluşturun, her projede yeniden kullanın
- **JLCPCB entegrasyonu** — fiyat ve stok bilgisiyle parça kataloğu
- **Freerouting entegrasyonu** — Java/Docker üzerinden otomatik PCB yönlendirme
- **Görsel geri bildirim** — izlenebilirlik için anlık görüntüler ve oturum günlükleri
- **Çok platformlu** — Windows, Linux, macOS

### Hızlı Başlangıç

1. [KiCAD 9.0+](https://www.kicad.org/download/) kurun
2. [Node.js 18+](https://nodejs.org/) ve [Python 3.11+](https://www.python.org/) kurun
3. Klonlayın ve derleyin:

```bash
git clone --branch stable https://github.com/mixelpixx/KiCAD-MCP-Server.git  # stable: son sürüm; main: henüz yayımlanmamış düzeltmeler de var
cd KiCAD-MCP-Server
npm install
npm run build
```

4. Yapay zekâ istemcinizi yapılandırın — bkz. [Platform Kılavuzu](../docs/PLATFORM_GUIDE.md)

### GitHub Copilot (VS Code)

Şablonu kopyalayın:

```bash
cp config/vscode-mcp.example.json .vscode/mcp.json
```

VS Code `.vscode/mcp.json` dosyasını kendiliğinden algılar ve sunucuyu kaydeder. Şablon `${workspaceFolder}` kullanır; herhangi bir yolu değiştirmeniz gerekmez.

### Claude Desktop

Yapılandırma dosyasını düzenleyin:

- **Windows:** `%APPDATA%\Claude\claude_desktop_config.json`
- **macOS/Linux:** `~/.config/claude/claude_desktop_config.json`

Örnek yapılandırma: `config/windows-config.example.json` veya `config/macos-config.example.json`

### Belgeler

- [**Tam README**](../README.md) — eksiksiz belgeler
- [Hızlı Başlangıç (Router Araçları)](../docs/ROUTER_QUICK_START.md) — ilk adımlar
- [Araç Envanteri](../docs/TOOL_INVENTORY.md) — mevcut tüm araçlar
- [Şema Araçları Başvurusu](../docs/SCHEMATIC_TOOLS_REFERENCE.md)
- [Yönlendirme Araçları Başvurusu](../docs/ROUTING_TOOLS_REFERENCE.md)
- [Footprint ve Sembol Oluşturma Kılavuzu](../docs/FOOTPRINT_SYMBOL_CREATOR_GUIDE.md)
- [JLCPCB Kullanım Kılavuzu](../docs/JLCPCB_USAGE_GUIDE.md)
- [Platform Kılavuzu](../docs/PLATFORM_GUIDE.md)
- [Değişiklik Günlüğü](../CHANGELOG.md)

### Topluluk

- [Tartışmalar](https://github.com/mixelpixx/KiCAD-MCP-Server/discussions) — sorular, fikirler, proje paylaşımı
- [Issues](https://github.com/mixelpixx/KiCAD-MCP-Server/issues) — hatalar ve özellik istekleri
- [Katkıda Bulunma](../CONTRIBUTING.md)

### Yapay Zekâ Bildirimi

> **Yapay Zekâ Desteğiyle Geliştirildi**
> Bu proje, yapay zekâ destekli kodlama araçlarının (GitHub Copilot, Claude) yardımıyla geliştirildi.
> Tüm kod, proje yürütücüleri tarafından incelendi, test edildi ve bütünleştirildi.
> Yapay zekâ araçları geliştirmeyi hızlandırmak için kullanıldı — yaratıcı kararlar, mimari ve sorumluluk tümüyle yazarlara aittir.

### Sorumluluk Reddi

> **Garanti Yoktur — Kullanım Riski Size Aittir**
>
> Bu proje, açık ya da zımni hiçbir garanti verilmeksizin sunulur. Yazarlar ve katkıda bulunanlar, bu yazılımın kullanılmasından ya da kullanılamamasından doğan hiçbir zarardan sorumlu tutulamaz; bunlara aşağıdakiler dahildir, ancak bunlarla sınırlı değildir:
>
> - Üretilen şemalardaki, PCB yerleşimlerindeki ya da üretim dosyalarındaki hatalar
> - Hatalı tasarımların donanıma, bileşenlere ya da cihazlara verdiği zarar
> - Üretim hatalarından ya da yanlış siparişlerden doğan mali kayıplar
> - KiCAD proje dosyalarında veri kaybı ya da bozulma
>
> Yapay zekânın ürettiği tasarım önerileri, yetkin bir mühendislik incelemesinin yerini tutmaz. Güvenlik açısından kritik uygulamalar (tıbbi cihazlar, havacılık, otomotiv vb.) bağımsız bir uzman doğrulamasını zorunlu kılar.
>
> Bu proje MIT Lisansı ile lisanslanmıştır; lisans da her türlü sorumluluğu reddeder.

<div align="right"><a href="#top"><img src="https://img.shields.io/badge/%E2%96%B4_top-grey?style=flat-square" alt="back to top"></a></div>
