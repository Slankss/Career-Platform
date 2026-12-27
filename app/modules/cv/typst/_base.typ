// CV şablonlarının ortak gövdesi.
// Güvenlik: kullanıcı metni bu kaynağa hiçbir zaman yazılmaz. Tüm veri `sys.inputs.data` içinde JSON
// olarak gelir ve dizge olarak basılır; Typst dizgeleri işaretleme olarak yorumlamaz.

#let has(value) = value != none and value != "" and value != ()

#let maybe-link(label, url) = if has(url) { link(url, label) } else { label }

#let join-parts(parts, separator) = parts.filter(has).join(separator)

#let multiline(value) = value.split("\n").filter(has).join(linebreak())

#let head-block(data, style, accent) = {
  let contacts = data.contacts.map(item => maybe-link(item.text, item.url)).join([ #sym.dot.c ])
  align(if style.header == "center" { center } else { left }, {
    if has(data.name) {
      block(below: 0.55em, text(
        size: style.name-size,
        weight: "bold",
        fill: if style.accent-name { accent } else { black },
        data.name,
      ))
    }
    if has(data.label) { block(below: 0.6em, text(size: style.size + 1.5pt, data.label)) }
    if data.contacts.len() > 0 { block(below: 0pt, text(size: style.size - 0.5pt, contacts)) }
  })
}

#let entry-head(entry, style, prefix) = {
  let title = join-parts(
    (if has(entry.title) { strong(entry.title) }, if has(entry.subtitle) { entry.subtitle }),
    [ — ],
  )
  let title = if prefix != none { [#prefix#title] } else { title }
  let meta = join-parts((entry.date, entry.location), " | ")
  let meta-text = if has(meta) { text(fill: luma(70), size: style.size - 0.5pt, meta) }
  if style.entry == "side" {
    grid(columns: (1fr, auto), column-gutter: 1em, title, align(right, meta-text))
  } else if style.entry == "inline" {
    join-parts((title, meta-text), [ #sym.dot.c ])
  } else {
    title
    if meta-text != none { linebreak(); meta-text }
  }
}

#let entry-block(entry, style, prefix: none) = block(above: style.entry-gap, below: style.entry-gap, {
  block(above: 0pt, below: 0.5em, sticky: true, {
    entry-head(entry, style, prefix)
  })
  if has(entry.url) { block(above: 0.4em, below: 0.4em, text(size: style.size - 1pt, link(entry.url, entry.url))) }
  if has(entry.summary) { block(above: 0.45em, below: 0.45em, multiline(entry.summary)) }
  if entry.bullets.len() > 0 {
    list(..entry.bullets.map(item => [#item]))
  }
  if entry.tags.len() > 0 {
    block(above: 0.45em, text(size: style.size - 0.5pt, fill: luma(70), entry.tags.join(", ")))
  }
})

#let section-block(section, style) = {
  heading(level: 1, section.title)
  for paragraph in section.paragraphs {
    block(above: 0.5em, below: 0.5em, multiline(paragraph))
  }
  for (index, entry) in section.entries.enumerate() {
    let prefix = if style.numbered.contains(section.key) { [\[#(index + 1)\] ] }
    entry-block(entry, style, prefix: prefix)
  }
  for row in section.rows {
    block(above: 0.45em, below: 0.45em, {
      if has(row.value) { strong(row.label + ": "); row.value } else { row.label }
    })
  }
}

#let render(style) = {
  let data = json(bytes(sys.inputs.at("data", default: "{}")))
  let accent = rgb(data.accent)
  let heading-fill = if style.heading == "accent" { accent } else { black }

  set document(title: data.name, author: data.name)
  set page(paper: "a4", margin: style.margin)
  set text(font: data.fonts, size: style.size, lang: data.language, hyphenate: false)
  set par(leading: style.leading, justify: false)
  set list(indent: 0.4em, body-indent: 0.5em, spacing: style.leading + 0.1em, marker: [•])
  show link: set text(fill: black)
  show heading.where(level: 1): it => block(above: style.section-gap, below: 0.7em, sticky: true, {
    text(size: style.size + 1.5pt, weight: "bold", fill: heading-fill, it.body)
    if style.heading != "plain" {
      v(-0.6em)
      line(length: 100%, stroke: 0.6pt + heading-fill)
    }
  })

  head-block(data, style, accent)
  for section in data.sections {
    section-block(section, style)
  }
}
