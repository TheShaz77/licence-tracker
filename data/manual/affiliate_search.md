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
- The tracker scans the [iGaming Industry publisher directory](https://igamingindustry.org/portals/),
  [AffPapa's public affiliate listings](https://affpapa.com/best-igaming-affiliates/),
  and QMRA publisher links without an API key. Directory market tags guide
  research. A complete directory scan replaces the previous list.
- The tracker checks candidate websites and their linked disclosures for
  first-person evidence of commission on action by a referred player at a
  gambling operator. A publisher-stated target market or a matching QMRA
  market certificate supplies the market evidence. The record cites both
  sources and gives the date of the evidence check. The verifier checks each publisher once across its saved search markets and
  can publish an evidenced market that never appeared in the search results.
  The first refresh with saved web leads rechecks the backlog without calling
  a search provider. Subsequent refreshes check up to 60 sites, starting with
  the least recently reviewed. The Affiliate leads tab shows whether a page
  was accessible, whether paid referrals were verified, and which markets
  have supporting evidence. Creator profiles and tracking links need manual review.
  The last verified evidence is retained when pages are unavailable.
- The optional search-provider scan rotates across every non-excluded
  jurisdiction. It searches in English and in local languages where
  configured. Queries include review sites, comparison publishers, operator
  partnerships, corporate disclosures, publishers' locations and creator
  channels on YouTube, Twitch, TikTok, Kick, Instagram, Facebook and X.
  It gives each market an initial pass before starting the next type of
  search and can rotate through later Brave result pages. Configure the
  `BRAVE_SEARCH_API_KEY` or `TAVILY_API_KEY` repository Actions secret to
  enable up to 30 search requests per refresh. If both are set, Tavily can
  take over when Brave is unavailable.
- **Affiliate search coverage** shows qualified entries, publisher-directory
  candidates, site checks, completed web queries and publishing scope.
  **Affiliate leads** includes markets outside the current spreadsheet
  footprint. Verified evidence for those markets remains visible in the review
  queue until that market is eligible for publication. Prohibited jurisdictions
  are excluded.
- For a web lead, inspect the disclosure for who earns the commission, what
  the referred player does, and which third-party gambling operator receives
  the player. Record an evidenced market and the primary source URL in
  [reviewed disclosures](affiliate_reviewed_disclosures.csv). For creators,
  cite a public account or business page plus its disclosure. Keep internal
  acceptance decisions separate. Search results alone never create a
  qualified affiliate row.

The review queue keeps up to 400 web leads per market, prioritising evidence
signals. It retains the last results during a search outage. The count measures
discovery coverage across publishers and markets. Undisclosed or private
referral relationships cannot be enumerated from public evidence.
