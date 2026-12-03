# Affiliate search coverage

Qualification means evidence that a person or company directs players to an
independent sportsbook, casino, poker room or similar operator for commission.
Publisher disclosures, corporate filings and an operator's named commercial
partner disclosure can establish the activity. A gambling licence, government
listing and trade association membership are optional. Ads, affiliate
software, a bookmaker's own partner program and affiliate links without
remuneration evidence are insufficient by themselves.

The [direct-disclosure batch](affiliate_market_disclosures.csv) and the
[existing evidence list](affiliate_disclosures.csv) populate the Affiliates
tabs. A target market is not a legal domicile. The tracker stores both the
country basis and compensation evidence; a public listing leaves internal
customer acceptance undetermined.

| Search area | Searches and sources | Current coverage |
| --- | --- | --- |
| North America | `sportsbook affiliate disclosure commission account registration`; public company filings | United States and Canada have direct evidence. Mexico has [Central Apuestas México](https://centralapuestas.mx/divulgacion-de-afiliados/) as an identified publisher outside the configured tracker country list. |
| British Isles and Malta | `casino publisher paid referrals affiliate disclosure`; [RAiG members](https://www.raig.org/membership/members/); [iGB shortlist](https://www.igbaffiliate.com/en/articles/people/igb-affiliate-awards-2026-shortlist-revealed/) | United Kingdom, Ireland, Isle of Man and Malta have entries. Gibraltar, Jersey and Guernsey need more independent-publisher or creator checks. |
| Continental Europe | `Affiliate Provision Anmeldung Wettanbieter`; `commission inscription affiliation paris sportifs`; `commissione affiliazione registrazione`; `comissão afiliação cria conta`; `affiliate verklaring commissie registratie casino` | Spain, France, Germany, Austria, Italy and Portugal have direct evidence. Dutch [KVA affiliates](https://kva.nl/leden/kva-affiliate-leden/) are leads for publisher verification. Belgium and Switzerland remain open. |
| Nordics and Baltics | `casino affiliate provision registrerar`; `casino affiliate provisjon`; publisher affiliate and corporate terms | Denmark, Sweden, Norway and Estonia have entries. Finland needs more verification of publisher identity and paid referrals. |
| Central and Eastern Europe | `sázkové kanceláře affiliate provize registrace`; `bukmacher afiliacja prowizja rejestracja`; `cazinouri comision link afiliere`; `στοιχηματικές affiliate προμήθεια εγγραφή` | Czechia, Greece and Romania have entries. Poland needs further verification. |
| Latin America and Caribbean | `divulgación afiliados comisión registro apuestas`; `divulgação afiliados comissão cadastro apostas`; public terms and commercial disclosures | Brazil and Colombia have entries. Argentina and Curaçao need follow-up on paid referral evidence. |
| Asia-Pacific and Africa | `bookmaker comparison disclosure earn commission on sign-up`; creator and publisher disclosures | Australia and South Africa have entries. [CasinoGuide PH](https://casinoguide.ph/disclaimer/) discloses commissions in the Philippines, which is outside the configured tracker country list. New Zealand needs more verified sources. |

The normal affiliate refresh collects candidate links from [QMRA](https://qmra.eu/members/affiliates/)
and [KVA](https://kva.nl/leden/kva-affiliate-leden/) in
`data/debug/qmra_affiliate_leads.json` and `data/debug/kva_affiliate_leads.json`.
The directories provide discovery coverage for many markets but don't enumerate
every affiliate and their listing alone does not prove the compensation model.
The direct search covers businesses outside both directories.
