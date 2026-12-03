# Files you download yourself

A few registers block automated downloads (or ask robots not to download them).
For those, download the file in your browser and upload it here with the name
below. The tracker reads it on the next run and alerts on changes as usual;
upload a fresh copy whenever the register updates.

| File name | Where to get it | How often it changes |
|---|---|---|
| `fincen.xlsx` (or .xls/.csv/.txt) | msb.fincen.gov → MSB Registrant Search → search all states → Download | weekly |
| `us_ma.xlsx` | mass.gov → "Download a list of approved licensees" → Money transmitter licensee list | quarterly |
| `us_ak.pdf` | commerce.alaska.gov → Division of Banking & Securities → Money Service Businesses → MSB Licensee List | a few times a year |
| `za_tppp.pdf` | resbank.co.za → What we do → Payments and settlements → Regulation → public register of third-party payment providers | every few months |
| `za_so.pdf` | same page → public register of system operators | every few months |
| `za_pchso.pdf` | same page → public register of PCH system operators | every few months |
| `za_banks_locally.pdf`, `za_banks_foreign.pdf`, `za_banks_branches.pdf`, `za_banks_mutual.pdf` | resbank.co.za → Prudential regulation → SA registered banks and representative offices (Locally controlled banks, Foreign controlled banks, Branches of foreign banks, Mutual banks) | a few times a year |
| `za_casp.pdf` (or .xlsx) | fsca.co.za → news item "list of currently approved crypto asset service providers" → the list | only needed if the automatic link stops working |
| `affiliate_disclosures.csv` | Paid player-referral evidence for the separate Affiliates vertical | as evidence is reviewed |
| `affiliate_market_disclosures.csv` | Direct publisher disclosures found by searching individual iGaming markets | as evidence is reviewed |
| `igaming_affiliates.csv` | Optional customer-acceptance entries for affiliates and service providers | whenever your policy list changes |

The South African Reserve Bank's robots.txt asks automated tools not to download
its PDFs, so those lists only update when you upload a new copy here.

## iGaming business roles and customer acceptance

Use `affiliate_disclosures.csv` for the `Affiliates (all countries)` and
`Country (Affiliates)` tabs. An **Affiliate**
refers players to an iGaming operator for commission, such as revenue share,
CPA or a hybrid. SEO, influencer campaigns, PPC and content can all support
referrals, but on their own do not establish an affiliate relationship. A
**Service Provider** supplies B2B products or services to the iGaming industry.
**Operators** take bets or offer gambling to players directly.

Each affiliate row records the public evidence, compensation description and
an evidenced jurisdiction. Use a legal name where verified or the public
business name when it is the only evidenced identity. List known trading names
and channels together so a publisher is not counted once per brand. Add more
reviewed files to `affiliate_files` in the source configuration to import
whole batches on the normal tracker run. Review primary-source disclosures
before adding leads found in industry award shortlists, association lists or
vendor registers. Those lists describe candidate businesses and their scope
varies by source.

For market-led searches see [Affiliate search coverage](affiliate_search.md).
Use `Jurisdiction basis` to distinguish a confirmed incorporation or business
address from an evidenced consumer market. A market-only row leaves legal
domicile unresolved and does not record an acceptance decision.

The Pennsylvania vendor report is refreshed with the tracker. Its explicit
commission or CPA affiliate descriptions can populate the vertical. Entries
whose descriptions only identify a potential affiliate or whose U.S. location
cannot be confirmed go to
`data/debug/pa_affiliate_candidates.json` for review. Pennsylvania-derived
rows with a published U.S. address appear under the United States.

Provide the evidence, its public URL and the jurisdiction. Use the optional
`Register record key` to copy a known permission onto the affiliate row. The
affiliate remains visible with `No gambling licence recorded` when a licence
is unavailable.

Use `igaming_affiliates.csv` for policy decisions. The original headers still
work and default to Affiliate. Add a `Category` column to enter Service
Providers and a `Role evidence link` column for source links. Public evidence
entries leave customer acceptance blank. Keep confidential decisions and
supporting material out of a public repository.

Use an ISO-2 jurisdiction code (for example `GB`) or the country name. Both
lists follow the tracker's existing jurisdiction rules and produce no
gambling-licence alerts.
