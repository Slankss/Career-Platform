// Klasik: tek sütun, sade başlıklar. Tablo, ızgara ve ikon içermez; otomatik okuyan sistemler için en güvenli düzen.
#import "_base.typ": render

#render((
  header: "center",
  heading: "rule",
  entry: "stack",
  accent-name: false,
  numbered: (),
  size: 10.5pt,
  name-size: 20pt,
  leading: 0.62em,
  margin: (x: 2cm, y: 1.8cm),
  section-gap: 1.3em,
  entry-gap: 0.9em,
))
