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

| Search area | Searches and sources | Starting coverage |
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

## Recurring discovery

- The regular tracker refresh reads current KVA certificates and checks each
  publisher name and certified website. KVA's Code section 1.1 and note 7
  describe operator payments under tracked referral agreements. These rows
  identify the Dutch target market and cite the individual certificate. They
  leave the specific payment model and legal domicile unspecified.
- The [iGaming Industry publisher directory](https://igamingindustry.org/portals/)
  is scanned even when no search API key is available. Only its publisher
  profiles are collected. The tracker carries over the publisher's displayed
  market as a research hint and keeps the last complete scan on an outage.
  Publishers already represented for the same market are skipped in the queue.
  Review each candidate's own disclosures before publishing it as an affiliate.
- The optional Tavily search rotates across the markets in
  `sources.igm_acceptance_affiliates.web_search.markets`. It searches in the
  configured language for direct disclosures, comparison and editorial sites,
  tipsters and creators, and iGaming media and player-acquisition companies.
  Its creator searches also cover YouTube, Twitch, TikTok and Kick directly
  through the search index.
  It gives each market an initial pass before starting the next type of search.
  Set the repository Actions secret `TAVILY_API_KEY` to enable this part of
  the search. Each normal refresh requests up to 24 basic searches.
- **Affiliate search coverage** shows qualified entries, publisher-directory
  candidates, completed web queries, and markets outside the tracker’s
  current scope. **Affiliate leads** lists open web, directory and vendor leads.
  Confirm a market using the publisher’s disclosure or other primary evidence.
- For a web lead, inspect the disclosure for who earns the commission, what
  the referred player does, and which third-party gambling operator receives
  the player. Record an evidenced market and the primary source URL in
  [reviewed disclosures](affiliate_reviewed_disclosures.csv). For creators,
  cite a public account or business page plus its disclosure. Keep internal
  acceptance decisions separate. Search results alone never create a
  qualified affiliate row.

The review queue keeps up to 300 web leads per market, prioritising evidence
signals. It retains the last results during a search outage. The count measures
discovery coverage across publishers and markets. Undisclosed or private
referral relationships cannot be enumerated from public evidence.
