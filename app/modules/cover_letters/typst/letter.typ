// Ön yazı: CV şablonlarıyla aynı yazı tipi, vurgu rengi ve kenar boşlukları; tek sütun, sade mektup düzeni.
// Güvenlik: kullanıcı metni bu kaynağa hiçbir zaman yazılmaz. Tüm veri `sys.inputs.data` içinde JSON
// olarak gelir ve dizge olarak basılır; Typst dizgeleri işaretleme, içe aktarma ya da dosya yolu olarak yorumlamaz.

#let data = json(bytes(sys.inputs.at("data", default: "{}")))
#let has(value) = value != none and value != "" and value != ()
#let accent = rgb(data.accent)
#let size = 10.5pt

#set document(title: data.title, author: data.name)
#set page(paper: "a4", margin: (x: 2.2cm, y: 2cm))
#set text(font: data.fonts, size: size, lang: data.language, hyphenate: false)
#set par(leading: 0.68em, justify: false)

#if has(data.name) {
  block(below: 0.5em, text(size: 18pt, weight: "bold", fill: accent, data.name))
}
#if data.contacts.len() > 0 {
  block(below: 0pt, text(size: size - 0.5pt, fill: luma(70), data.contacts.join([ #sym.dot.c ])))
}
#if has(data.name) or data.contacts.len() > 0 {
  v(0.5em)
  line(length: 100%, stroke: 0.6pt + accent)
}

#v(1.4em)
#if has(data.date) { block(below: 1.2em, text(fill: luma(70), data.date)) }
#if has(data.recipient) { block(below: 1.4em, strong(data.recipient)) }

#for paragraph in data.paragraphs {
  block(above: 0pt, below: 1.05em, paragraph.join(linebreak()))
}
