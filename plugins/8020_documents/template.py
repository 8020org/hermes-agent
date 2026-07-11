"""Versioned, fixed Glaswerk offer presentation."""

from __future__ import annotations


TEMPLATE_VERSION = "glaswerk-offer-v1"

HTML_TEMPLATE = r"""<!doctype html>
<html lang="de">
<head>
  <meta charset="utf-8">
  <title>Angebot {{ offer_number }}</title>
  <style>
    @page { size: A4; margin: 17mm 17mm 20mm; }
    * { box-sizing: border-box; }
    body { color: #17252b; font-family: "DejaVu Sans", sans-serif; font-size: 9.5pt; line-height: 1.42; }
    header { align-items: flex-start; display: flex; justify-content: space-between; margin-bottom: 17mm; }
    .logo { height: 48px; width: 210px; }
    .sender { color: #46616d; font-size: 8pt; line-height: 1.45; text-align: right; }
    .recipient { margin-bottom: 13mm; min-height: 31mm; }
    .eyebrow { color: #397f82; font-size: 8pt; font-weight: 700; letter-spacing: .09em; text-transform: uppercase; }
    h1 { color: #12384a; font-size: 22pt; line-height: 1.1; margin: 2mm 0 3mm; }
    .meta { border-left: 3px solid #58c5c7; display: grid; gap: 1.5mm 5mm; grid-template-columns: 38mm 1fr; margin: 6mm 0 8mm; padding: 3mm 5mm; }
    .meta dt { color: #46616d; }
    .meta dd { font-weight: 600; margin: 0; }
    table { border-collapse: collapse; margin-top: 7mm; width: 100%; }
    th { background: #12384a; color: #fff; font-size: 8pt; padding: 2.5mm 2mm; text-align: left; }
    td { border-bottom: 1px solid #d8e1e5; padding: 3mm 2mm; vertical-align: top; }
    .num { text-align: right; white-space: nowrap; }
    .totals { margin: 5mm 0 8mm auto; width: 78mm; }
    .totals div { display: flex; justify-content: space-between; padding: 1.4mm 2mm; }
    .totals .gross { background: #e7f5f5; border-top: 2px solid #58c5c7; color: #12384a; font-size: 12pt; font-weight: 700; }
    .terms { background: #f2f6f7; border-radius: 2mm; padding: 4mm 5mm; }
    .terms ul { margin: 2mm 0 0; padding-left: 5mm; }
    footer { bottom: 7mm; color: #607681; font-size: 7pt; left: 17mm; position: fixed; right: 17mm; text-align: center; }
  </style>
</head>
<body>
  <header>
    <img class="logo" src="{{ logo_data_uri }}" alt="Glaswerk Rhein">
    <div class="sender">
      <strong>Glaswerk Rhein GmbH</strong><br>
      Rheinuferstraße 20 · 50668 Köln<br>
      +49 221 8020 200 · service@glaswerk-rhein.de<br>
      HRB 802020, Amtsgericht Köln · USt-IdNr. DE802080208
    </div>
  </header>

  <section class="recipient">
    {{ customer.name }}<br>
    {% if customer.street is defined %}
    {{ customer.street }}<br>
    {{ customer.postal_code }} {{ customer.city }}<br>
    {% endif %}
    {{ customer.email }} · {{ customer.phone }}
  </section>

  <div class="eyebrow">Ihr Fahrzeugglas-Angebot</div>
  <h1>Angebot {{ offer_number }}</h1>
  <p>Guten Tag {{ customer.name }},</p>
  <p>vielen Dank für Ihre Anfrage. Gern bieten wir Ihnen die folgenden Leistungen für Ihr Fahrzeug an.</p>

  <dl class="meta">
    <dt>Angebotsdatum</dt><dd>{{ issue_date_de }}</dd>
    <dt>Gültig ab / bis</dt><dd>{{ effective_date_de }} / {{ valid_until_de }}</dd>
    <dt>Fahrzeug</dt><dd>{{ vehicle.make }} {{ vehicle.model }}</dd>
    <dt>Kennzeichen</dt><dd>{{ vehicle.registration_plate }}</dd>
    <dt>FIN</dt><dd>{{ vehicle.vin }}</dd>
    <dt>Versicherung</dt><dd>{{ insurer.name }}</dd>
    <dt>Schadennummer</dt><dd>{{ insurer.claim_number }}</dd>
  </dl>

  <table>
    <thead><tr><th>Leistung</th><th class="num">Menge</th><th>Einheit</th><th class="num">Einzel netto</th><th class="num">Netto</th></tr></thead>
    <tbody>
      {% for item in line_items %}
      <tr><td>{{ item.description }}</td><td class="num">{{ item.quantity_de }}</td><td>{{ item.unit }}</td><td class="num">{{ item.unit_net_de }} EUR</td><td class="num">{{ item.net_de }} EUR</td></tr>
      {% endfor %}
    </tbody>
  </table>

  <section class="totals">
    <div><span>Nettosumme</span><strong>{{ totals.net_de }} EUR</strong></div>
    <div><span>Umsatzsteuer {{ totals.vat_rate_de }} %</span><strong>{{ totals.vat_de }} EUR</strong></div>
    <div class="gross"><span>Gesamtsumme</span><span>{{ totals.gross_de }} EUR</span></div>
  </section>

  <section class="terms">
    <strong>Hinweise und Konditionen</strong>
    <ul>{% for term in terms %}<li>{{ term }}</li>{% endfor %}</ul>
  </section>
  <p>Dieses Angebot bestätigt weder eine Kostenübernahme noch eine Erstattung durch die genannte Versicherung.</p>
  <p>Freundliche Grüße<br><strong>Ihr Team von Glaswerk Rhein</strong></p>

  <footer>Glaswerk Rhein GmbH · Festes Angebotslayout {{ template_version }} · Alle Beträge in EUR</footer>
</body>
</html>
"""
