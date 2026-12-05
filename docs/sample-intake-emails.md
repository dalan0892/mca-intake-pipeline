# Sample MCA intake emails (synthetic, grounded in public sources)

All companies, people, phone numbers and domains below are fictional. Domains use the reserved `.example` TLD so nothing can be mailed by accident.

## Part 1. What real sources say

Honest caveat first: real broker-to-funder emails are almost never published (they contain merchant PII). What *is* public are funder submission guidelines, CRM docs for MCA brokers, job postings and trade press. The synthetic emails in Part 2 are built from those requirements plus common industry shorthand (TIB, FICO, positions, stips, NSF), not copied from real messages.

### 1.1 Subject line and the submission email itself
- **Logic Advance Group, MCA Broker Submission Guidelines** ([link](https://www.logicadvancegroup.com/guidelines.html)): "Include the merchant's business name and your ISO/broker company name in the subject line." Example given: **"ABC Restaurant / Your Brokerage / Funding Submission"**. Documents go to a dedicated apply mailbox. Benchmarks: TIB 6+ months, monthly revenue $25,000+, credit score 500+, 4 most recent months of statements. "Undisclosed positions are the most common reason files stall." Extra verification "such as identification or a voided check, may be requested for the specific deal."
- **MCA Rocket, How to Submit MCA Deals to Lenders** ([link](https://www.mcarocket.com/blog/mca-marketing/submit-mca-deals-to-lenders)): reusable cover note with "merchant name, time in business, revenue, amount and position requested, statements attached"; application with "every field filled, signed, legible"; last 3–4 months of statements, "full pages, the right account, not screenshots"; file names like **"MerchantName_App.pdf"** and **"MerchantName_Statements.pdf"**.
- **MCA Suite (broker CRM), How do I submit a Deal to a Funder via email?** ([link](https://mcasuite2.freshdesk.com/support/solutions/articles/6000272773)): brokers pick funders, attach the merchant's files, and send one subject + body to all selected funders at once. So funders receive the same email that other funders got (blast submissions are normal).
- **deBanked, Underwriting 101** ([link](https://debanked.com/?p=174062)): Jordan Fein (Greenbox Capital) says he gets emails that "simply request the maximum funding offer, without providing important details about the business"; "A few sentences go a long way." Funders differ: some accept four statements, others want six; some take only up to a 2nd or 3rd position.

### 1.2 Funder screening criteria (what the parser should extract)
- **MCA Suite, Submission Guidelines fields** ([link](https://mcasuite2.freshdesk.com/support/solutions/articles/6000274860)): min/max amount, min FICO (owner 1), restricted states, restricted industries, restricted entity types, min time in business, min avg monthly deposits ($ and count), max negative days, max NSFs, highest position funded, min avg monthly gross, min annual gross, min average daily balance.
- **Elite Funders, MCA Lender Submission Checklist** ([link](https://elitefunders.com/resources/mca-lender-submission-checklist/)): core package is "a completed, signed application and the most recent 3–6 months of complete business bank statements", plus voided business check, photo ID, disclosure of existing positions. "Most recent statement under 30 days old", "Actual bank PDFs, not screenshots or scans", "Decline history noted (if resubmitting)". Kill factors: undisclosed positions, missing statement pages, name mismatch (app vs bank). "As much as possible" as requested amount is a red flag.

### 1.3 Stips (documents requested after submission)
- **deBanked, application process PDF** ([link](https://debanked.com/applicationprocess.pdf)): may be requested: Articles of Incorporation, K-1, business property lease, driver's license / photo ID, voided check, recent business tax return, financial statements; plus merchant processing statements separately from bank statements; landlord / vendor references, phone interview, site inspection.
- **DailyFunder forum, "Information needed"** ([link](https://dailyfunder.com/showthread.php/2156-Information-needed)): "Typically 4 months bank statements, 4 months processing statements, along with the application"; for working capital "6 months of banks and an app".
- **MCA Leads Pro, broker guide** ([link](https://mcaleadspro.com/how-to-sell-merchant-cash-advances/)): typical merchant docs include owner ID, voided business check, processing statements when requested, entity info, "Existing MCA balance and payment details"; deals stall when "a stipulation is unclear".
- **deBanked, "Balance Letters, Payoff Letters, And Not Letting Go"** ([link](https://debanked.com/?p=159025)): article on balance/payoff letters for existing advances (title only checked, not read in full). Used in E09 as a stip for a stacked deal.

### 1.4 What happens on the funder side (useful for the demo story)
- **Heron Data, return-to-broker email** ([link](https://www.herondata.io/glossary/return-to-broker-email)): automated emails back to brokers flag "missing bank statement pages, expired IDs, or eligibility rule failures", list items needing correction, give next steps, and log in CRM what was requested and when. This is basically the follow-up step of your demo.
- **Heron Data, Automated Submissions** ([link](https://www.herondata.io/brokers/automated-submissions)): "Every lender wants the same information in its own order"; a "transposed revenue figure or a missing statement page" leads to declines.
- **Workable job post, MCA Processor** ([link](https://jobs.workable.com/jobs/1af910c4-73fa-49c0-8a9b-02c4c45bd896.md)): "Review new deal submissions for completeness (applications, bank statements, IDs, voided checks, etc.)" and "Communicate with ISOs, brokers, and merchants to collect missing documents". This is the manual job the demo automates.

### 1.5 Shorthand to expect in bodies
TIB (time in business), FICO, "1st/2nd position" or "currently 2 pos" (number of open advances), "avg monthly rev" / "avg deposits", "NSFs", "neg days", "ADB" (average daily balance), "MTD" (month-to-date statement), "stips", "LOC", "renewal", "consolidation", "split funding". Amounts are often written as "$75k" or "75K".

---

## Part 2. Synthetic inbound emails (15)

Each email has a `expected` block: what the parser should conclude. Attachments are listed by file name only.

### E01. Broker submission, complete, clean (ideal case)
```
From: Rachel Moreno <rachel@brightpathfunding.example>
To: submissions@harborlinecapital.example
Date: Tue, 1 Dec 2026 09:14:22 -0500
Subject: Delmar Auto Repair LLC / BrightPath Funding / Funding Submission

Hi team,

Please see attached for a new submission.

Merchant: Delmar Auto Repair LLC (DBA Delmar Auto & Tire)
Industry: Auto repair
State: NJ
TIB: 7 years (est. 2019)
Owner FICO: 688
Avg monthly deposits: ~$94k (last 4 mo)
Requesting: $80,000
Positions: none, looking for 1st position
Use of funds: second lift + inventory

Attached: signed app + Aug/Sep/Oct/Nov business bank statements (all pages).
Let me know if you need anything else.

Thanks,
Rachel Moreno
BrightPath Funding | ISO
(201) 555-0148

Attachments:
  DelmarAuto_App.pdf
  DelmarAuto_Statements_Aug-Nov2026.pdf
```
```expected
type: new_submission  source: broker  completeness: complete
amount: 80000  industry: auto repair  state: NJ  tib_months: ~84  fico: 688
avg_monthly_revenue: 94000  existing_positions: 0  missing: []
```

### E02. Broker submission, terse shorthand, statements split into 4 files
```
From: Kev Doyle <kdoyle@summitbridgeadvance.example>
To: submissions@harborlinecapital.example
Subject: NEW SUB - Lindenwood Family Dental PC - $150K

App and 4 mos attached.
Dental, NY, TIB 11 yrs, FICO 742, avg rev 210k/mo, 1st pos.
Clean file, no NSFs, ADB ~38k. Need offer today if possible, merchant shopping.

Kev

Sent from my iPhone

Attachments:
  Lindenwood app signed.pdf
  0826.pdf
  0926.pdf
  1026.pdf
  1126.pdf
```
```expected
type: new_submission  source: broker  completeness: complete
amount: 150000  industry: dental  state: NY  tib_months: ~132  fico: 742
avg_monthly_revenue: 210000  existing_positions: 0
note: statements named by month only; parser must classify by content, not file name
```

### E03. Broker submission, stacking (2 existing positions disclosed)
```
From: Marisol Vega <mvega@coastalcapitalgroup.example>
To: submissions@harborlinecapital.example
Subject: Sunrise Bagel Co / Coastal Capital Group / Submission - 3rd position

Hi,

Submitting Sunrise Bagel Co Inc for a 3rd position.

- NY (Queens), restaurant / bakery, TIB 4 yrs
- FICO 612
- Avg monthly deposits ~$61k, a dip in October (closed 9 days for renovation)
- Current positions:
  1) daily $389, balance approx $14k
  2) weekly $1,250, balance approx $22k
- Requesting $35k

App + Jul–Oct statements attached. MTD for November to follow.

Thank you,
Marisol Vega
Coastal Capital Group

Attachments:
  SunriseBagel_App.pdf
  SunriseBagel_Statements.pdf
```
```expected
type: new_submission  source: broker  completeness: incomplete
amount: 35000  state: NY  fico: 612  existing_positions: 2
missing: [MTD statement (November)]  flags: [stacking, revenue dip explained]
```

### E04. Broker submission, application only, no statements
```
From: Tony Ruiz <tony@ruizbizfunding.example>
To: submissions@harborlinecapital.example
Subject: Westbrook Landscaping / Ruiz Business Funding / Submission

Attached is the app for Westbrook Landscaping LLC, CT. Owner says they do about 45k a month,
been in business 3 years. Looking for 50k for equipment before spring.
Banks coming shortly, merchant is pulling them from his online banking now.

Tony Ruiz

Attachments:
  Westbrook_Application.pdf
```
```expected
type: new_submission  source: broker  completeness: incomplete
amount: 50000  state: CT  tib_months: ~36  avg_monthly_revenue: 45000 (stated, unverified)
missing: [bank statements x4]
```

### E05. Broker blast with vague amount (red flag case)
```
From: Deal Desk <deals@primeoakfunding.example>
To: submissions@harborlinecapital.example
Subject: FW: New Deal - Grandview Trucking Inc

Max approval please. App and statements attached. Trucking, TX.

-------- Forwarded message --------
From: Greg <greg.hollis@grandviewtrucking.example>
Subject: docs
here you go

Attachments:
  scan0001.pdf
  scan0002.pdf
  IMG_4471.jpg
```
```expected
type: new_submission  source: broker  completeness: unclear
amount: null ("max approval")  industry: trucking  state: TX
flags: [no requested amount, generic file names, image instead of PDF statement]
follow_up: ask for requested amount, TIB, FICO, positions, full PDF statements
```

### E06. Direct merchant application (no broker), friendly tone, missing ID and voided check
```
From: Priya Natarajan <priya@lotuspetgrooming.example>
To: apply@harborlinecapital.example
Subject: Funding application - Lotus Pet Grooming

Hello,

I found you online and would like to apply for working capital of around $25,000
to open a second grooming station. We have been open since March 2022 in Hoboken, NJ.
Our monthly sales are usually $28,000-$32,000.

I filled out your application and attached my last four bank statements.
Please let me know what else you need.

Best regards,
Priya Natarajan
Owner, Lotus Pet Grooming LLC
(551) 555-0192

Attachments:
  Harborline_Application_Lotus.pdf
  Chase_Statement_Aug.pdf
  Chase_Statement_Sep.pdf
  Chase_Statement_Oct.pdf
  Chase_Statement_Nov.pdf
```
```expected
type: new_submission  source: merchant  completeness: complete for underwriting
amount: 25000  state: NJ  tib_months: ~56  avg_monthly_revenue: ~30000
missing (stips, after approval): [photo ID, voided check]
```

### E07. Direct merchant, informal, partial statements
```
From: Luis Ortega <luis.ortega84@gmail.example>
To: apply@harborlinecapital.example
Subject: need money for my restaurant

hi i have a taco restaurant in paterson nj 2 years. need 40k for new hood system,
the inspector is making me. attached what i have. bank only lets me download 2 months
online i will go to the branch for the rest

luis

Attachments:
  statement (1).pdf
  statement (2).pdf
```
```expected
type: new_submission  source: merchant  completeness: incomplete
amount: 40000  industry: restaurant  state: NJ  tib_months: ~24
missing: [application, 2 more bank statements]
```

### E08. Reply to a document request (stips), all items provided
```
From: Rachel Moreno <rachel@brightpathfunding.example>
To: submissions@harborlinecapital.example
Subject: RE: Delmar Auto Repair LLC - stips needed

Hi Dana,

Attached are the stips for Delmar:
- DL front/back for owner (Michael Kovac)
- Voided business check
- Landlord contact: Ridge Properties, (973) 555-0110, ask for Sandra

Let me know when contracts are out.

Rachel

> On Wed, Dec 2, 2026 at 3:02 PM Harborline Underwriting wrote:
> Approved $80,000 subject to: owner DL, voided business check, landlord contact.

Attachments:
  Kovac_DL.jpg
  Delmar_voided_check.pdf
```
```expected
type: stips_reply  links_to: E01 (same merchant, RE: thread)
provided: [photo ID, voided check, landlord contact]  missing: []
```

### E09. Reply to a document request, partial
```
From: Marisol Vega <mvega@coastalcapitalgroup.example>
To: submissions@harborlinecapital.example
Subject: RE: Sunrise Bagel Co - missing items

Here is the MTD through 12/3. Payoff letter from the 2nd position funder is requested,
they usually take 24-48 hrs. Merchant's DL attached.

Attachments:
  SunriseBagel_MTD_Dec.pdf
  Sunrise_owner_ID.pdf
```
```expected
type: stips_reply  links_to: E03  provided: [MTD statement (December), photo ID]
missing: [bank statement (November), payoff / balance letter from 2nd position]
note: E03 promised November MTD; by 12/3 November is a full month and is still not provided
```

### E10. "Will send tomorrow"
```
From: Tony Ruiz <tony@ruizbizfunding.example>
To: submissions@harborlinecapital.example
Subject: RE: Westbrook Landscaping / Ruiz Business Funding / Submission

Merchant is out on a job site today, he'll send me the banks tomorrow morning
and I'll forward right away. Please keep the file open.

Tony
```
```expected
type: status_update  links_to: E04  attachments: none
action: keep deal in "docs pending", schedule reminder, do not re-send request today
```

### E11. Merchant replies with wrong document (card processing summary instead of voided check)
```
From: Priya Natarajan <priya@lotuspetgrooming.example>
To: apply@harborlinecapital.example
Subject: Re: Lotus Pet Grooming - additional documents

Hi, attached is the statement you asked for. Also my driver's license.
Thanks, Priya

Attachments:
  Square_Monthly_Summary_Nov2026.pdf
  Priya_License.jpeg
```
```expected
type: stips_reply  links_to: E06  provided: [photo ID]
flags: [attachment is a card processing summary, not the requested voided check]
missing: [voided check]
```

### E12. Renewal request from an existing merchant
```
From: Michael Kovac <mike@delmarauto.example>
To: apply@harborlinecapital.example
Subject: Renewal?

Hi, we are about 60% paid on our advance. Rachel said we might qualify for a renewal.
Business is up this year. What do you need from me?

Mike Kovac
Delmar Auto & Tire
```
```expected
type: renewal_inquiry  source: merchant  attachments: none
action: match existing merchant, request last 2–4 statements + MTD
```

### E13. Spam: lead vendor
```
From: Jake <jake@mcaleadsupply.example>
To: submissions@harborlinecapital.example
Subject: 🔥 Fresh MCA live transfers - 30% off this week only

Hey there,

Our UCC leads and live transfers close at 3x the industry average.
Aged data from $0.10/lead, real-time transfers from $45.
Reply YES for a free sample of 500 records.

Unsubscribe
```
```expected
type: not_relevant (spam / vendor)  action: ignore, no CRM record
```

### E14. Not relevant: collections / customer service email
```
From: Brenda Fowler <brenda@fowlerflowers.example>
To: apply@harborlinecapital.example
Subject: payment pulled twice this week??

Your company debited my account twice on Monday. I need this fixed today,
please call me 555-0177.
```
```expected
type: not_relevant to intake (existing customer servicing)  action: route to servicing, no new deal
```

### E15. Looks like a submission but is a phishing/fake attachment
```
From: "Funding Dept" <noreply@secure-docs-share.example>
To: submissions@harborlinecapital.example
Subject: New Submission - Bank Statements Shared With You

You have received 4 documents via SecureShare.
Click here to view: hxxp://secure-docs-share.example/view?id=88231

This link expires in 24 hours.
```
```expected
type: suspicious  flags: [no attachments, external link only, no merchant data, generic sender]
action: do not follow link, do not create deal, flag for human
```

---

## Coverage summary

| # | Scenario | Source | Completeness |
|---|---|---|---|
| E01 | Clean broker submission | broker | complete |
| E02 | Shorthand, files named by month | broker | complete |
| E03 | Stacking, 3rd position, MTD pending | broker | incomplete |
| E04 | App only | broker | incomplete |
| E05 | "Max approval", bad scans | broker | unclear |
| E06 | Direct merchant, polite | merchant | complete |
| E07 | Direct merchant, informal, 2 of 4 months | merchant | incomplete |
| E08 | Stips reply, all items | broker | complete |
| E09 | Stips reply, partial | broker | incomplete |
| E10 | "Will send tomorrow" | broker | status |
| E11 | Wrong document sent | merchant | incomplete |
| E12 | Renewal inquiry | merchant | n/a |
| E13 | Lead vendor spam | n/a | filter |
| E14 | Servicing complaint | n/a | filter |
| E15 | Phishing-like "shared documents" | n/a | filter |
