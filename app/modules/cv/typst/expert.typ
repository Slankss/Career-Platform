// Akademik / Uzman: sertifikalar ve yayınlar öne alınır (sıra sunucuda belirlenir), yayınlar numaralanır.
#import "_base.typ": render

#render((
  header: "center",
  heading: "accent",
  entry: "side",
  accent-name: false,
  numbered: ("publications",),
  size: 10.5pt,
  name-size: 19pt,
  leading: 0.65em,
  margin: (x: 2.2cm, y: 2cm),
  section-gap: 1.35em,
  entry-gap: 0.9em,
))
