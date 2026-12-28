/* Füllt <select data-vorlagen> mit den Jinja- und Brevo-Vorlagen.
   data-standard: Text für die leere Auswahl. Die gespeicherte Auswahl bleibt
   erhalten, auch wenn Brevo gerade nicht erreichbar ist. */
(function () {
  function setVorlage(select, wert) {
    if (![...select.options].some((o) => o.value === wert)) {
      const name = wert.replace("jinja:", "[Jinja] ").replace("brevo:", "[Brevo] ID ");
      select.add(new Option(name, wert));
    }
    select.value = wert;
  }
  window.setVorlage = setVorlage;

  function fuelle(select, daten) {
    const wert = select.value;
    select.replaceChildren();
    if (select.dataset.standard) select.add(new Option(select.dataset.standard, ""));
    for (const [titel, vorlagen] of Object.entries(daten.gruppen)) {
      const gruppe = document.createElement("optgroup");
      gruppe.label = titel;
      vorlagen.forEach((v) => gruppe.append(new Option(v.name, v.wert)));
      select.append(gruppe);
    }
    if (daten.hinweis) {
      const hinweis = new Option(daten.hinweis, "hinweis");
      hinweis.disabled = true;
      select.add(hinweis);
    }
    setVorlage(select, wert);
  }

  const auswahlen = document.querySelectorAll("select[data-vorlagen]");
  if (!auswahlen.length) return;
  fetch("/admin/aussendungen/vorlagen")
    .then((antwort) => antwort.json())
    .then((daten) => auswahlen.forEach((select) => fuelle(select, daten)))
    .catch((fehler) => console.error("Vorlagen nicht geladen", fehler));
})();
