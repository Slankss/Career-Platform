# İş keşfi (job discovery) kaynak araştırması, 24.12.2026

**İşaretler:** **[D]** = sayfayı açtım veya isteği kendim attım. **[A]** = yalnızca arama özetinden, birincil kaynaktan doğrulanmadı. **[?]** = doğrulanamadı.

## Sonuç

- Türkiye için resmî ve anahtarsız bir toplu iş ilanı kaynağı bulamadım.
- Türkiye tarafında en sağlam yol iki parçalı. Birincisi, şirket listenizdeki firmaların herkese açık ATS uçlarını taramak. İkincisi, kendi Gmail'inize gelen iş alarmı e-postalarını ayrıştırmak.
- Remote/AB tarafı Himalayas, Jobicy, Arbeitnow, RemoteOK ve HN ile anahtarsız başlayabilir.
- Google for Jobs tabanlı ücretli API'ler (SerpApi, muhtemelen JSearch) Türkiye için işe yaramayabilir. Türkiye, Google'ın [iş arama ülke listesinde](https://developers.google.com/search/docs/appearance/structured-data/job-posting) ve [SerpApi ülke listesinde](https://serpapi.com/google-jobs-countries) yok [D].

## 1. Resmî ve ücretsiz API'ler, feed'ler

| Kaynak | Anahtar, limit | Önemli şartlar | Alanlar, not |
|---|---|---|---|
| [Adzuna](https://developer.adzuna.com/docs/terms_of_service) [D] | `app_id` + `app_key`, ücretsiz. Sayısal limit sayfada yok, hesapta görünüyor | "Adzuna" atfı zorunlu (en az 116x23 px, linkli). Kişisel arama serbest. Login arkasında gösterim, tam açıklama kullanımı ve ilan sayısı/maaş ortalaması yayınlamak ticari lisans ister. Kapanan ilanlar kaldırılmalı | [Açıklama yalnızca parça](https://developer.adzuna.com/docs/search). Maaş (tahmin bayrağı `salary_is_predicted`), konum, şirket. **TR desteği [?]**, gördüğüm üçüncü taraf ülke listelerinde TR yok |
| [Jooble](https://help.jooble.org/en/support/solutions/articles/60001448238-rest-api-documentation) [D] | Form ile anahtar. Ücretsiz 100 istek/gün, ülke alan adı başına ayrı anahtar | Kullanım şartları metnine ulaşamadım [?]. Üçüncü taraflar "toplam 500 istek" diyor [A], resmî yardım sayfasıyla çelişiyor | `title, location, snippet, salary, source, link, company, updated`. POST `/api/{key}`. TR için `tr.jooble.org` anahtarı gerekir (TR alan adını test etmedim [?]) |
| [Careerjet v4](https://www.careerjet.com.tr/partners/api) [D] | Publisher hesabı, site başına anahtar, Basic auth. `user_ip` ve `user_agent` zorunlu | [Şartlar](https://www.careerjet.com.tr/partners/api/terms-and-conditions): toplu çekme, bağımsız veri ürünü, rakip arama servisi ve AI eğitimi yasak. Amaç iş arayana gösterip Careerjet'e trafik göndermek. Cache maddesi yok | `https://search.api.careerjet.net/v4/query`, `page_size` en çok 100, `page` en çok 10, parça açıklama. `tr_TR` locale [A]. IP whitelist iddiası [?] |
| [Remotive](https://github.com/remotive-com/remote-jobs-api) [D] | Anahtarsız. Günde en çok 4 çekim önerisi, dakikada 2 üstü engelleniyor | Link ve atıf zorunlu, 24 saat gecikme, başka iş panolarına aktarmak yasak | `salary`, `candidate_required_location`, tam HTML. **Bugün genel uç yalnızca 12 ilan döndürdü** [D], değeri düşük |
| [RemoteOK](https://remoteok.com/api) [D] | Anahtarsız `/api` | Takip edilebilir (nofollow olmayan) link ve atıf zorunlu, logo izinsiz kullanılamaz | `position, tags, location, salary_min/max, description, apply_url` |
| [Arbeitnow](https://www.arbeitnow.com/blog/job-board-api) [D] | Anahtarsız, sayfa başına 300, saatlik güncelleme, limit belirtilmemiş | Ücretsiz. Ticari kullanım için yazara aylık ücret teklifi | Avrupa odaklı, ATS kaynaklı. `remote` (boolean), `visa_sponsorship` filtresi, tam HTML, maaş alanı yok |
| [Himalayas](https://himalayas.app/api) [D] | Anahtarsız (düşük limit) veya ücretsiz anahtarla 60/dk, 10.000/gün. Sayfa başına 20 | `applicationLink` aynen kullanılmalı, kaynak linki, başka aggregator'lara aktarmak yasak, süresi dolanlar kaldırılmalı | `locationRestrictions, timezoneRestrictions, min/maxSalary, expiryDate`, tam HTML. `country=TR` çalışıyor, denememde 307 sonuç (dünyaya açık ilanlar dahil olabilir) |
| [Jobicy](https://jobicy.com/jobs-rss-feed) [D] | Anahtarsız, 30 istek/sn/IP | Atıf ve link, cache, kapananları işaretleme. Dakika 00'da zamanlama yapılmaması isteniyor | Son 7 gün, 3 saat gecikme. `geo=turkiye` slug'ı mevcut. Maaş alanları, tam HTML, RSS de var |
| [We Work Remotely](https://weworkremotely.com/api-terms-and-guidelines) [A] (sayfa 403) | RSS herkese açık | RSS için atıf yeterli. API şartları veriyi kopyalamayı/saklamayı yasaklıyor, rakip uygulama olamaz | RSS'i saklayacaksanız şartları tarayıcıdan okuyun |
| [Working Nomads](https://www.workingnomads.com/api/exposed_jobs/) [D] | Anahtarsız JSON | Resmî doküman ve şart bulamadım [?] | `url, title, description, company_name, tags, location, pub_date` |
| [The Muse](https://www.themuse.com/developers/api/v2) [?] | Opsiyonel anahtar [A] | Hem doküman hem deneme isteğim 403 verdi | ABD ağırlıklı bilinir (doğrulamadım). Atlayın |
| [Reed](https://www.reed.co.uk/developers/jobseeker) [D] | Ücretsiz anahtar, Basic auth, istek başına 100 | Limit ve şartlar sayfada yok | Yalnızca reed.co.uk (İngiltere). Gereksiz |
| [Findwork](https://findwork.dev/developers/) [?] | Sayfa login istiyor | Doğrulanamadı | Atlayın |
| [USAJobs](https://developer.usajobs.gov/api-reference/get-api-search) [D] | Anahtar gerekli | | ABD kamu ilanları, ilgisiz |
| [EURES](https://europa.eu/eures/portal/) [A] | Genel API yok | API ile veri çekmek yalnızca tanınmış EURES ortaklarına açık, scraping yasak ([portal şartları](https://eures.europa.eu/data-protection-statements/data-protection-statement-and-specific-terms-and-conditions-use-eures-portal-services_en), açamadım) | AEA + İsviçre. Kullanmayın. Apify "EURES" aktörleri resmî değil |
| [HN Who is hiring](https://github.com/HackerNews/API) [D] | Anahtarsız. Firebase'de "şu an rate limit yok" | Yorumlar serbest metin | `https://hn.algolia.com/api/v1/search_by_date?tags=story,author_whoishiring` ile aylık başlığı bulun (Aralık 2026 id: `50716606`), yorumlar için `tags=comment,story_50716606` |
| GitHub listeleri [A] | GitHub API | Depo lisansına bağlı | [turkiye-remote-sirketler](https://github.com/dpdev69/turkiye-remote-sirketler) (TR'den işe alan yabancı şirketler, günlük güncelleme iddiası) ATS taraması için iyi bir tohum liste olabilir. [frontendistanbul/jobs](https://github.com/frontendistanbul/jobs) eski |

## 2. Aggregator ve scraper servisleri

| Servis | Fiyat, limit | Not |
|---|---|---|
| [JSearch](https://rapidapi.com/letscrape-6bRBa3QguO5/api/jsearch/pricing) [A] | 200 istek/ay ücretsiz. $25 / 10k, $75 / 50k, $150 / 200k | Google for Jobs türevi. TR kapsamı şüpheli, ücretsiz planda elle test edin |
| [SerpApi](https://serpapi.com/pricing) [D] | 250 arama/ay ücretsiz (50/saat). "Legal Shield" $150/ay planından itibaren | [Google Jobs](https://serpapi.com/google-jobs-api) ülke listesinde TR yok. Google davayı 17.12.2026'da geri çekmiş ([PPC Land](https://ppc.land/google-drops-its-serpapi-lawsuit-after-363-days-and-two-dismissals/), tek kaynak [A]) |
| [Google Cloud Talent Solution](https://docs.cloud.google.com/talent-solution/docs) [A] | Ücretli GCP | İlan kaynağı değil. Kendi yüklediğiniz ilanlar üzerinde arama motoru (bu ayrım genel bilgime dayanıyor). Gereksiz |
| [TheirStack](https://theirstack.com/en/pricing) [D] | 350 kredi/ay ücretsiz, 1 ilan = 1 kredi. $19 / 1.500 kredi | Ücretli seçenekler içinde denemesi en kolayı. TR hacmini ücretsiz krediyle ölçün |
| [Fantastic.jobs (Apify)](https://apify.com/fantastic-jobs/career-site-job-listing-api/api/cli) [A] | Yaklaşık $4-6 / 1.000 ilan, sayfalar tutarsız | Şirket kariyer siteleri (ATS) verisi |
| [Coresignal](https://coresignal.com/pricing/) [D] | 7 gün / 2.000 kredi deneme, $49/ay'dan | Bireysel araç için pahalı |
| Üçüncü taraf LinkedIn API'leri | Değişken | Yüksek risk. Proxycurl, LinkedIn davası sonrası kapandı ([LinkedIn açıklaması](https://news.linkedin.com/2025/LinkedInWinsLegalBattleToProtectMemberData) [A]). Kullanmayın |

## 3. Anahtarsız ATS uçları (Türkiye için ana yol)

| ATS | URL | Not |
|---|---|---|
| [Greenhouse](https://docs.greenhouse.io/job-board.html) [D] | `GET https://boards-api.greenhouse.io/v1/boards/{token}/jobs?content=true` | GET için auth yok. Limit "uygulanabilir", sayı yok. `title, location, updated_at, absolute_url, content, departments` |
| [Lever](https://github.com/lever/postings-api) [D] | `GET https://api.lever.co/v0/postings/{site}?mode=json&skip=&limit=`, AB için `api.eu.lever.co` | `workplaceType, country, salaryRange` (opsiyonel), tam açıklama. 2/sn limiti başvuru POST'ları için |
| [Ashby](https://developers.ashbyhq.com/docs/public-job-posting-api) [D] | `GET https://api.ashbyhq.com/posting-api/job-board/{name}?includeCompensation=true` | `isRemote, workplaceType, descriptionPlain, publishedAt, compensation` |
| [Workable](https://help.workable.com/hc/en-us/articles/115012771647-Using-the-Workable-API-to-create-a-careers-page) [D] | `GET https://www.workable.com/api/accounts/{sub}?details=true` | 429 verebildiği bildiriliyor [A] |
| [SmartRecruiters](https://developers.smartrecruiters.com/reference/v1listpostings) [D] | `GET https://api.smartrecruiters.com/v1/companies/{id}/postings?limit=100&offset=0` (`&country=tr`) | Açık ilanlar için auth yok. Açıklama için ilan detayı ayrıca çekilir (genel bilgim [?]) |
| [Recruitee](https://docs.recruitee.com/reference/authentication-1) [D] | `https://{company}.recruitee.com/api/offers` | **10 Şubat 2027'den sonra token zorunlu, aksi halde 401.** Yeni adaptör yazmayın |
| [Teamtailor](https://support.teamtailor.com/en/articles/11171756-rss-feed-how-to-guide) [A] | `https://{kariyer-alan-adı}/jobs.rss?per_page=200&offset=0` | Özel alan adı yaygın. Maaş yok |
| [Personio](https://developer.personio.de/docs/integration-of-open-positions) [A] | `https://{company}.jobs.personio.de/xml?language=en` | XML, kimlik bilgisi gerekmez |
| [BambooHR](https://apify.com/devilscrapes/bamboohr-jobs-scraper) [A] | `https://{slug}.bamboohr.com/careers/list` | Belgesiz uç, özet döner, her an değişebilir |
| Workday [A] ([not](https://dev.to/glitchbound/workdays-job-api-tells-you-there-are-2000-jobs-then-says-0-on-page-two-2c8e)) | `POST https://{tenant}.wd{N}.myworkdayjobs.com/wday/cxs/{tenant}/{site}/jobs` gövde `{"appliedFacets":{},"limit":20,"offset":0,"searchText":""}` | Belgesiz. `limit` en çok 20. `total` sonraki sayfalarda 0 dönebiliyor, boş sayfada durun |

**Canlı deneme [D]:**
- `api.lever.co/v0/postings/trendyol` 200 döndü, 36 ilan (yalnızca 1'inin başlığında "engineer/developer" geçiyor).
- SmartRecruiters `DeliveryHero?country=tr` 13 ilan döndü.
- Tahminle denediğim `useinsider` (Lever) ve `peakgames` (Greenhouse) 404 verdi. Slug tahmin edilmemeli, kariyer sayfasından tespit edilmeli.

**ATS tespiti (şirket listeniz için):**
1. Domain üzerinde `/careers`, `/jobs`, `/kariyer`, `/career`, `/join-us` yollarını ve `careers.`, `jobs.`, `kariyer.` alt alanlarını deneyin. Ana sayfadaki "Kariyer/Careers" linkini de izleyin.
2. Yönlendirme sonrası son URL'de ve HTML'deki `href`, `src`, `iframe` değerlerinde desen arayın:
   - `(boards|job-boards)(\.eu)?\.greenhouse\.io/(embed/job_board\?for=)?{token}`
   - `jobs(\.eu)?\.lever\.co/{site}`
   - `jobs\.ashbyhq\.com/{name}`
   - `apply\.workable\.com/{sub}`
   - `(jobs|careers)\.smartrecruiters\.com/{id}`
   - `{x}\.recruitee\.com`, `{x}\.jobs\.personio\.(de|com)`, `{x}\.bamboohr\.com`
   - `{t}\.wd\d+\.myworkdayjobs\.com/(xx-XX/)?{site}`
   - Teamtailor için `teamtailor-cdn` izi, sonra `/jobs.rss` denemesi
3. İlgili API ile doğrulayın, `ats_type`, `ats_slug`, `checked_at` alanlarını saklayın. Elle düzeltme alanı ekleyin.
4. JS ile yüklenen sayfalarda bulunamayabilir. Yedek olarak sayfadaki `JobPosting` JSON-LD'sini okuyun.
5. **Nezaket:** robots.txt'ye uyun, kendini tanıtan bir User-Agent kullanın (kişisel bilgi içermeden), host başına yaklaşık 1 istek/sn, günde 1-4 tarama, 429'da `Retry-After` ve üstel bekleme.
6. **SSRF:** Sunucu kullanıcı kaynaklı domain/URL çekeceği için yalnızca http(s) kabul edin, özel ve loopback IP'leri (yönlendirmelerden sonra da) engelleyin, boyut ve zaman aşımı koyun.

## 4. Türkiye kaynakları

İncelediklerimin hiçbirinde iş arayan tarafa açık resmî API veya partner feed bulamadım. "Bulamadım", "yoktur" demek değildir.

| Kaynak | Bulgu | Otomatik erişim |
|---|---|---|
| kariyer.net | [robots.txt](https://www.kariyer.net/robots.txt) [D] ilan sayfalarını genel olarak kapatmıyor, `/filtre`, özgeçmiş ve hesap yolları kapalı. [Hizmet sözleşmesi](https://www.kariyer.net/veri-politikamiz/hizmet-sozlesmesi) 403 verdi, scraping maddesi [?] | İzin veren bir yol yok. robots.txt izin sayılmaz. Scrape etmeyin |
| LinkedIn | [User Agreement 8.2](https://www.linkedin.com/legal/user-agreement) [D] script, robot ve bot erişimini yasaklıyor. [Yardım sayfası](https://www.linkedin.com/help/linkedin/answer/a1341387) veri kopyalayan **tarayıcı eklentilerini de** yasaklıyor | **Yasak** |
| Indeed TR | [robots.txt](https://tr.indeed.com/robots.txt) [D] `/viewjob` ve `/rss` kapalı. Genel Publisher API kullanımdan kalkmış [A] | **Yasal yol yok** (ToS metnini okumadım) |
| Youthall | [Kullanıcı sözleşmesi](https://www.youthall.com/en/legal/user-agreement/) bot/scraper ile veri toplamayı yasaklıyor [A]. [robots.txt](https://www.youthall.com/robots.txt) taramaya izin verse de sözleşme yasaklıyor | **Yasak** |
| Techcareer.net | [robots.txt](https://www.techcareer.net/robots.txt) [D] serbest, `sitemap-jobs.xml` var. Kullanım şartları [?], API/RSS bulamadım | Belirsiz. Şartları okumadan çekmeyin, gerekirse izin isteyin |
| Secretcv | [robots.txt](https://www.secretcv.com/robots.txt) [D] arama ve sorgu parametreli yollar kapalı. Şartlar [?] | İzinli yol yok |
| Eleman.net | [robots.txt](https://www.eleman.net/robots.txt) [D] birçok parametreli ve `.html` yol kapalı. Şartlar [?] | İzinli yol yok |
| Yenibiris | robots.txt 403, şartlar [?] | İzinli yol yok |
| Kodilan | [robots.txt](https://kodilan.com/robots.txt) [D] `search=yes, ai-train=no, use=reference`. API/RSS [?] | Belirsiz, sahibine sorun |
| İŞKUR | [Web arayüzü](https://esube.iskur.gov.tr/Istihdam/JobsOnAirQuickIl.aspx) var, resmî API/açık veri bulamadım [A] | İzinli yol yok |
| Patika | API/RSS ve şartlar [?] | Belirsiz |
| startups.watch | robots.txt 200 döndü, API ve şartlar [?]. İlan kaynağından çok şirket listesi | Belirsiz |
| Teknopark sayfaları | Ortak bir feed bulamadım [?] | Her site ayrı değerlendirilmeli. Firmalarını şirket listesine tohum yapmak daha verimli |

## 5. Hukuk ve etik

Bu bölüm hukuki danışmanlık değildir.

- **Sözleşme riski:** LinkedIn, Youthall gibi sitelerde hesap açmışsanız sözleşme ihlali hesabın kapatılmasına yol açabilir. hiQ v. LinkedIn yıllar sürüp uzlaşmayla bitti. Herkese açık veriyi çekmek belirli koşullarda bilgisayar suçu sayılmasa da sözleşme ihlali iddiası ayrı kalıyor ([Bloomberg Law](https://news.bloomberglaw.com/artificial-intelligence/linkedins-war-against-bot-scrapers-ramps-up-as-ai-gets-smarter) [A]).
- **AB veri tabanı hakkı:** [C-762/19 CV-Online Latvia v Melons](https://www.scl.org/12290-cjeu-search-engine-copying-of-databases-infringes-sui-generis-right-where-it-adversely-affects-database-maker-investment/) (2021) [A] doğrudan iş ilanı arama motoruyla ilgili. Veri tabanı yatırımına zarar veren kopyalama ihlal sayılabiliyor. Türkiye'de FSEK karşılığını doğrulamadım [?].
- **KVKK/GDPR:** İlanda İK görevlisinin adı veya e-postası kişisel veridir. "Alenileştirme" (KVKK m.5/2-d) amaç sınırı olmadan serbest kullanım hakkı vermez ([açıklama](https://www.duralhukuk.com/blog-detay/alenilestirilmis-kisisel-veri-nedir-sitenizdeki-iletisim-bilgilerini-herkes-kullanabilir-mi-kvkk-m5-2-d) [A]). Scraping'e özel bir Kurul kararı bulamadım [?]. Tek kişilik, kendi barındırdığınız kullanım riski azaltır. Başkalarına açarsanız veri sorumlusu olursunuz. Mevcut toplu mail özelliği açısından toplanan İK adreslerine gönderim ayrıca değerlendirilmeli.
- **Kamuya açık platform olursa:** İş aracılığı İŞKUR izni gerektirebilir ([4904 s.K. ilgili maddeler](https://www.alomaliye.com/2003/07/05/4904-sayili-turkiye-is-kurumu-kanununun-ozel-istihdam-burolari-ile-ilgili-maddeleri/) [A]). Yayına açmadan önce hukukçuya sorun.

**Güvenli desenler, sırayla:**
1. Resmî API ve RSS (atıf ve kaynak linkiyle).
2. Herkese açık ATS uçları.
3. **Gmail'deki kendi iş alarmı e-postalarınızı ayrıştırmak.** Yalnızca başlık, şirket, konum ve link çıkarın. Linkleri sunucudan otomatik açmayın, aksi halde yine otomatik erişim olur. Şablonlar değişeceği için hata toleranslı yazın.
4. Kullanıcının ilan metnini yapıştırması.
5. URL'den içe aktarma, yalnızca izinli siteler için. LinkedIn, Indeed, kariyer.net URL'lerinde "metni yapıştır" ekranına düşün.
6. Bookmarklet veya eklenti: kullanıcı tetiklese bile **LinkedIn'de yasak kapsamına giriyor**. "Güvenli" diye sunmayın, yapılacaksa izinli siteler veya seçili metni aktarma ile sınırlayın.

## 6. Öneri

**Tier 1, anahtarsız, hemen**
- ATS adaptörleri: Greenhouse, Lever, Ashby, Workable, SmartRecruiters. Teamtailor ve Personio ikinci adım.
- Himalayas, Jobicy (`geo=turkiye`), Arbeitnow, RemoteOK, HN.
- Gmail iş alarmı ayrıştırma ve metin yapıştırma.

**Tier 2, ücretsiz anahtar**
- Jooble (TR anahtarı alınıp kapsam ölçülmeli).
- Careerjet (`tr_TR`, yalnızca kullanıcı aramasında canlı sorgu, toplu biriktirme yok).
- Himalayas anahtarı, AB için Adzuna (parça açıklama).

**Tier 3, opsiyonel ve ücretli**
- TheirStack veya Fantastic.jobs, ancak ücretsiz deneme TR'de anlamlı hacim gösterirse.
- JSearch/SerpApi yalnızca yurt dışı aramaları için.

**Adaptör tasarımı**
- Arayüz: `JobProvider.fetch(query|company, since) -> Iterable[NormalizedJob]`. Kaynak başına politika: `min_interval`, `storable`, `attribution_html`, `mode` (`poll` veya `live_search`).
- Şema: `id, source, source_job_id, url, apply_url, title, title_norm, company_id, company_name_norm, location_raw, country, city, workplace_type (onsite|hybrid|remote|unknown), remote_regions[], tr_eligible (yes|no|unknown), employment_type, seniority, salary_min, salary_max, salary_currency, salary_period, salary_is_predicted, description_text, description_is_snippet, tags[], posted_at, expires_at, first_seen_at, last_seen_at, status, raw_json`
- Tekillik: birincil `(source, source_job_id)`. Kaynaklar arası `sha1(company_norm | title_norm | city_or_remote)`. Türkçe normalizasyonda İ/ı dönüşümüne dikkat edin, "A.Ş.", "Ltd." gibi ekleri atın. Kayıtları silmeyin, kaynak linklerini tek ilan altında birleştirin ve her atfı koruyun. ATS kaydını kanonik sayın.
- Yenileme: ATS ve Himalayas 6-12 saatte bir, Remotive günde en çok 4, HN aylık başlık için günlük, Gmail saatlik. Jobicy için dakika 00'dan kaçının.
- Cache: ETag/`Last-Modified` varsa kullanın. ATS'te art arda 2 başarılı taramada görünmeyen ilanı `closed` yapın (hatalı yanıtta kapatmayın). Kısmi pencere sunan feed'lerde (Jobicy 7 gün) bu kuralı kullanmayın, `expiryDate` veya durum ucuna bakın.
- HTML açıklamaları mutlaka sanitize edin.

**Gerçekçi Türkiye kapsamı**
- Kapsam kısmi olacak. kariyer.net ve LinkedIn'deki yerli ilanların büyük kısmına programatik erişemezsiniz.
- ATS taraması yalnızca bu sistemleri kullanan şirketleri (tahminim: daha çok teknoloji firmaları ve çok uluslular) kapsar. Oranı ölçmedim.
- İlk iş olarak mevcut şirket listenizde ATS tespitini çalıştırıp kaç şirkette sonuç çıktığını sayın. Tier 3'e para harcama kararını bu sayıya göre verin.
- Arayüzde "TR ilanları için alarm e-postalarınızı bağlayın" yaklaşımını birinci sınıf özellik yapın.
- Remote/AB kapsamı belirgin şekilde daha iyi olur, ama "remote" ilanların çoğunda ülke kısıtı olabilir. `tr_eligible` filtresi bu yüzden gerekli.

## Özet karşılaştırma

| Kaynak | Kapsam | TR | Anahtar | Maliyet | ToS riski | Karar |
|---|---|---|---|---|---|---|
| ATS uçları | Şirket bazlı | Orta-düşük | Yok | Ücretsiz | Düşük | Tier 1, ana yol |
| Gmail alarm | Kullanıcının alarmları | İyi | Mevcut IMAP | Ücretsiz | Düşük | Tier 1 |
| Himalayas | Remote | Kısmi | Opsiyonel | Ücretsiz | Düşük | Tier 1 |
| Jobicy | Remote | Kısmi | Yok | Ücretsiz | Düşük | Tier 1 |
| Arbeitnow | AB | Zayıf | Yok | Ücretsiz | Düşük-orta | Tier 1 |
| RemoteOK | Remote | Zayıf-kısmi | Yok | Ücretsiz | Düşük (atıf) | Tier 1 |
| HN | Küresel tech | Zayıf | Yok | Ücretsiz | Düşük | Tier 1 |
| Remotive | Remote | Zayıf | Yok | Ücretsiz | Orta | Atlanabilir |
| WWR RSS | Remote | Zayıf | Yok | Ücretsiz | Orta [A] | Şartları okuduktan sonra |
| Jooble | Çok ülkeli | Olası [?] | Var | 100/gün ücretsiz | Orta [?] | Tier 2, test edin |
| Careerjet | Çok ülkeli | Olası | Var | Ücretsiz (gelir paylaşımlı) | Orta | Tier 2, canlı arama |
| Adzuna | Belirli ülkeler | [?], muhtemelen yok | Var | Ücretsiz katman | Orta | Tier 2 (AB) |
| TheirStack | Küresel | Ölçülmeli | Var | 350 ücretsiz, $19+ | Orta | Tier 3 |
| JSearch / SerpApi | Google Jobs | Zayıf | Var | 200-250 ücretsiz | Orta | TR için önermiyorum |
| Coresignal | Küresel veri | Ölçülmeli | Var | $49+ | Orta | Gereksiz |
| EURES | AEA + CH | Yok [A] | Ortaklık | - | Yüksek (izinsiz) | Kullanmayın |
| LinkedIn / Indeed scraping | Geniş | İyi | - | - | Yüksek | Yapmayın |
| kariyer.net ve diğer TR panoları | Yerli | İyi | API bulunamadı | - | Orta-yüksek | Yalnızca e-posta alarmı ve yapıştırma |

## Başvurulan URL'ler

Yukarıdaki tablolarda bağlantılı olanlara ek olarak:
- https://developer.adzuna.com/overview
- https://jooble.org/api/about
- https://help.jooble.org/en/support/solutions/articles/60000922689-how-to-connect-to-the-jooble-rest-api
- https://hn.algolia.com/api
- https://jobicy.com/api/jobs?get=locations
- https://himalayas.app/jobs/api/search?country=TR&q=developer
- https://remotive.com/api/remote-jobs
- https://api.lever.co/v0/postings/trendyol?mode=json
- https://api.smartrecruiters.com/v1/companies/DeliveryHero/postings?country=tr
- https://developers.smartrecruiters.com/docs/posting-api
- https://docs.indeed.com/release-notes

Açılamayanlar: WWR şart ve RSS sayfaları, The Muse, yenibiris robots.txt, kariyer.net hizmet sözleşmesi (403), EURES şart sayfası (bağlantı hatası).