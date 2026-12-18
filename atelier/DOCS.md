# Atelier

Side-business tracker: orders, products and pricing, inventory, expenses. Open it from
the **Atelier** entry in the Home Assistant sidebar. All data lives on your Home Assistant
(`/data/atelier-data.json`, with 14 daily backups). Do not uninstall the app: that deletes
its data.

## eMAG sync

Atelier can watch your eMAG Marketplace account. Every few minutes it:

- adds new eMAG orders to Atelier, lowering inventory just like an order you enter by hand;
- keeps each imported order's status in step with eMAG (it never moves an order backwards,
  so an order you marked Delivered stays Delivered):
  - **Pending**: the order just arrived and is not acknowledged on eMAG yet (with
    **Acknowledge new orders automatically** on, Atelier acknowledges it right away and the
    order skips Pending);
  - **In Progress**: acknowledged and being prepared - it also moves here when you make the
    label in Atelier or eMAG shows the order as prepared / finalized;
  - **Shipped**: the courier has the parcel - set by the parcel tracking once the courier
    reports the hand-over (e.g. dropped in the easybox), or by hand;
  - **Delivered**: from the parcel tracking, or for cash on delivery once eMAG reports the
    cash as collected;
- sends a Home Assistant notification for new orders, cancellations, shipping updates,
  new return requests, return status changes, finalized refunds and low inventory.

It works with eMAG Romania, Bulgaria and Hungary. They are separate eMAG platforms, so
each is checked on its own and notifications say which one an order is from
("New eMAG HU order"). Prices of BG orders (EUR) and HU orders (HUF) are recorded in RON
at the National Bank of Romania exchange rate of the day; the order note keeps the
original amount. If no rate can be fetched, the price is left at 0 and the note says so;
once a rate is available Atelier fills it in by itself (unless you set the price by hand).

**Connection light.** Under *Home Assistant* (bottom left) an *eMAG* light shows whether
Atelier can reach eMAG: green when the last check worked, red when it failed or no check
ran for more than three check intervals. Hover it to see the reason; click it to open
Settings. It refreshes every minute.

### Setup

1. **API user.** In the eMAG Marketplace seller portal, make sure your user has API rights.
2. **IP whitelist.** eMAG only accepts API calls from whitelisted IP addresses. Add your
   home internet's public IP in the seller portal (My account > Technical details > Add new
   IP address); use the IP Home Assistant sees, not one shown on a device using a VPN.
   Selling on emag.bg or emag.hu too? Check the same page in those seller portals
   (marketplace.emag.bg, marketplace.emag.hu) and add the IP there if it is not listed.
   If your provider changes that IP, the sync stops until you update the whitelist; you
   get an "eMAG sync problem" notification. When eMAG itself has trouble (its servers answer
   502/503/504, time out or cannot be reached), you hear about it only if it lasts 20 minutes,
   once per outage, and "working again" when it is back; orders made meanwhile are picked up then.
3. **Configuration tab** of this app:
   - `emag_username` / `emag_password`: your eMAG API login.
   - `emag_countries`: the marketplaces you sell on (`ro`, `bg`, `hu`; all three by
     default). Remove the ones you do not use, or each check reports an error for them.
   - `notify_service`: your phone's notify service, e.g. `mobile_app_galaxy_s22_ultra`
     (Developer tools > Actions, search "notify."). Leave it empty to get the alerts as
     Home Assistant notifications instead.
   - `poll_minutes`: how often to check (2-60, default 5).
   - `auto_acknowledge`: confirm new orders on eMAG automatically (moves them to
     "In progress"). Off by default.
4. **Restart** the app.
5. In Atelier open **Settings > eMAG sync** to see the status.

The first check only records the orders already on eMAG; it does not import them, so
nothing you already entered by hand is duplicated. Every order after that is imported.

### Orders from before the sync

The first check does not import the orders already on eMAG. To follow one of them anyway:

- **Already in Atelier** (entered by hand): open it in **Orders**, fill in **eMAG order #**
  and the country, and save. Within a minute it takes its status from eMAG.
- **Not in Atelier yet:** in **Settings > eMAG sync**, type the number under **Add an
  existing eMAG order** and press **Add**. It is imported with its products and lowers
  inventory, like a new order.

Linked orders then follow eMAG like imported ones (cancellations, returns, refunds). A
shipped cash-on-delivery order is also marked Delivered once eMAG reports the cash as
collected. For the parcel itself, add its AWB number (see Parcel tracking).

## Label weight

The weight on a shipping label is calculated from the order:

- each product's **material weight** (Products), times the quantity;
- the inventory materials each product uses (for example a tea light), by their
  **Weight per unit** in Inventory;
- one box: the heaviest **Packaging weight** among the order's products, or, for a product
  without one, the **box weight** in Settings > Shipping labels (200 g by default).

It is rounded up to 10 g (at least 0.1 kg). The label dialog shows how it adds up and
lists missing weights; you can still change it before creating the label. Each product
card shows its own parcel weight.

## Working hours

Set them in **Settings > Working hours**: one time window for Monday - Friday and,
optionally, one for Saturday - Sunday (an end time earlier than the start runs past
midnight; times follow Home Assistant's time zone).

Inside working hours Atelier works normally. Outside them it still checks eMAG, imports
new orders, moves statuses and follows parcels, but it does nothing that makes noise or
calls a courier:

- no AWB is created and nothing is printed - the label buttons say so; press the button
  again to do it anyway;
- with **Acknowledge new orders automatically** on, new orders are acknowledged (and
  move to In Progress) only when working hours start; until then they stay Pending;
- with **Keep notifications until working hours start**, notifications are kept and
  sent as one summary when working hours begin.

**Only while my computer is on** (when printing through a computer, see *Printing through
a computer*): Atelier checks every 30 seconds whether the computer with the print relay
answers. While it is off or asleep it counts as outside working hours, exactly as above.
It works on its own (no hours set) or together with the hours.

### Printer light

The **Printer** light in the sidebar (under eMAG and ANAF) shows the label printer on your
computer:

- **green**: the computer is on, the print relay runs and the printer answers;
- **red**: the computer is on but the printer does not answer two checks in a row (switched off,
  out of Bluetooth range, or hung: switch it off and on). A single missed check - the Bluetooth
  printer often drops for about a minute - keeps it green, with a note when you hover it - or the print relay does not answer while Home Assistant says the computer is on
  (the relay's watchdog starts it again within 5 minutes);
- **grey**: the computer is off or asleep.

The print relay checks the printer every minute by connecting to it (nothing is printed).
To tell a stopped relay from a computer that is off, set **Computer in Home Assistant** in
**Settings > Label printer** to any entity of that computer, e.g. a System Bridge sensor
(`sensor.<computer>_load`): when it is unavailable the computer counts as off. Without it, a
relay that does not answer shows grey. Hover the light to see why, click it to open the
printer settings.

### Labels waiting to print

A label that cannot print right away - the computer is off or asleep, the printer is off,
or it is outside working hours - is not lost: it waits in Atelier (kept across restarts)
and prints by itself, in order, as soon as it can. **Settings > Label printer** lists the
waiting labels, with **Print them now** and buttons to remove them. You get one
notification when waiting labels have printed. If labels that could print (in working
hours, or sent with **Print now**) wait 30 minutes because the printer does not answer
(computer asleep or off, print relay stopped, printer off or out of Bluetooth range), you get
one **Labels waiting for the printer** notification; it counts in the Notifications number.
Labels held back only by working hours do not raise it. Labels still waiting after 14 days are
dropped (reprint the AWB from its order if needed).

After each label the printer is checked again for 2.5 minutes. The print relay only knows it
handed the label to the printer over Bluetooth, so if the printer drops off in that time the
label may not have come out: one **Label may not have printed** notification names the AWB.
If nothing came out, turn the printer on (in Bluetooth range) and press **Reprint** on the order.

## Vacation mode

**Settings > Vacation mode > Start vacation** sets the stock of every eMAG listing (all
enabled countries) to 0, so nobody can order while you are away. Atelier first saves each
listing's stock; **End vacation** puts it back. A listing whose stock you changed on eMAG
during the vacation is left as you set it. If eMAG fails for a country, press the button
again: both steps are safe to repeat. Orders placed before the vacation keep coming in.

## Product matching

eMAG orders are matched to Atelier products by code, never by name, so the eMAG listing
title can differ from the Atelier product name. A listing matches the product whose
**eMAG part number** equals the listing's part number (its eMAG product id or PNK work
too); a product with a blank eMAG part number matches on its **product code**. A product
sold under different part numbers (for example per country) takes them all,
comma-separated.

**Settings > eMAG sync > Check product matching** reads your listings for one country and
shows the product each one goes to; pick a product and press **Link** for the ones that do
not match. Orders for an unmatched listing are still imported, but without a product (no
inventory change) and they are listed under "eMAG products not linked to Atelier".

## Product stock

eMAG keeps the stock: your listings in RO, BG and HU share one stock, and every eMAG order lowers
it there. Atelier never counts stock itself, so the two can never disagree:

- After every sync Atelier reads the stock of the eMAG listing linked to each product (its
  **eMAG part number**, or its product code) and shows it on **Products** (*7 in stock*,
  *⚠️ 2 in stock*, *Out of stock on eMAG*). **Read eMAG stock** reads it at once.
- **Stock on eMAG** (in the product's details) changes the stock: the number is sent to eMAG
  and read back. A product linked to several listings is changed in the eMAG portal.
- **Low stock**: at **Settings > Low stock for products on eMAG** (default 3) or fewer, the
  product gets an orange badge, the Dashboard lists it, and you get one notification (again
  only after the stock went back above the limit).
- **Out of stock**: at 0 you get a separate **Out of stock** notification, even when the
  product was already low (again only after it was restocked and ran out once more).
- **Cancelled orders**: an eMAG order cancelled *before it was shipped* puts its pieces back on
  eMAG (eMAG does not do that by itself), once, with a notification. An order cancelled after
  shipping is left alone: the parcel is still on its way back. Returns are not added back either;
  change the stock by hand when the item is back and checked.
- Orders from other channels (Local, OLX, Vinted...) do not change the eMAG stock.
- During vacation mode the listings are held at 0 and stock changes are refused.

## Parcel tracking

Type the AWB number in the order editor (**AWB number**; labels created in Atelier fill it
in by themselves). Atelier asks the courier about the parcel every 30 minutes until it is
delivered (for up to 45 days):

- the latest courier status shows under the order status in **Orders**; click it for the
  full history and a link to the courier's tracking page;
- the order moves to **Shipped** and then **Delivered** by itself (never backwards, and
  never for cancelled or returned orders);
- you get a notification when a parcel is delivered, when a delivery attempt fails, when
  it waits in a locker / pickup point, and when it is coming back.
- **FAN Courier** parcels (13-digit AWB numbers, e.g. FANbox lockers): FAN Courier has no
  open tracking service, so Atelier follows the AWB status eMAG reports for the label (read
  with each sync) instead; the history is shorter, and the link opens FAN Courier's page.
- **GLS** parcels (eMAG Hungary "Pactic GLS" labels): GLS opens its tracking only to
  registered API accounts, so these follow eMAG's AWB status too, like FAN Courier; the
  link opens GLS's tracking page.

It works with eMAG Courier / EasyBox AWBs ("4EMG..."), which Sameday carries, with
Sameday AWBs, and with Packeta parcels (eMAG Hungary "Pactic Packeta" labels: 10-digit
numbers, or Z + 10 digits). The courier is the one eMAG names in the label's status
(GLS numbers are 10 digits too, like Packeta), otherwise it is recognised from the number. Only the AWB number
is sent to the courier. A number the courier does not
know is shown as "AWB not found" (checked three times, then left alone until you change it).

### Linking products

An eMAG order line is matched to an Atelier product when the eMAG part number (your
product code on eMAG) equals the product's **eMAG part number** field, or its **product
code**. Unmatched lines are imported under their eMAG name and listed in
**Settings > eMAG sync**, where you can link them; linking also fixes the orders already
imported.


Couriers keep the tracking history for a few months only. An AWB the courier no longer
knows, on an order that is already Delivered, Returned or Cancelled, shows as **old AWB -
no courier history** (not an error) and is not checked again. Many AWBs added at once
are checked in batches of 25 about half a minute apart, newest numbers first.

## Notifications

**Notifications** in the sidebar (🔔, with a red number) keeps two things. The number counts only
what needs you: the open to-dos plus the unread important messages.

- **Messages**: every phone notification Atelier sends (new orders, returns, labels, stock, ANAF...)
  is kept here too, newest first. Only the important ones arrive unread and count: a new return
  (return request, order returned), low or no stock on eMAG (Low stock, Out of stock) and problems (eMAG sync problem, ANAF connection, labels waiting for the printer, a label or an
  invoice not made, an order not acknowledged or not found). They stay unread until you click them
  or **Mark all read**. Shipping updates, new orders, deliveries, stock put back and the like arrive already
  read: they are on the page but do not raise the number. A newer message of the same kind replaces
  the older one, as on the phone.
- **To do**: work that needs you. It stays until the work is done and then closes by itself
  (listed under **Done**), wherever you did it:
  - **Approve the bill**: an expense Atelier added by itself (the eMAG invoices you tick when
    importing a payout) waits for your approval and counts on the Taxes page only once approved.
    **Approve**, **Reject** (kept, marked not deductible) or **Open** it; ticking **Approve this
    bill** in the expense editor or deleting the expense closes it too. Expenses you add yourself
    need no approval.
  - **Record the collection of eMAG payout ...**: after a payout is imported, its orders' invoices
    are listed with the amounts; **Record the collection** marks them collected (încasat) on the
    payout date (shown as *collected* under the order's invoice in Orders). Orders in the payout
    without an invoice are counted in the text; once they get one, the to-do comes back for them.
    Payouts imported before 1.32.0 are left alone.
  - **Import the latest eMAG payout**: no payout imported for 16 days while delivered eMAG orders
    wait for one. Importing the payout closes it; **Not now** hides it until the next gap.
  - **Invoice ... not collected after N days**: an eMAG order's invoice is still not paid 30 days
    after it was issued (no payout paid the order). Check the order in the eMAG portal, then import
    the payout that pays it: the to-do closes by itself. A returned order says to cancel the
    invoice with a storno. Cancelled orders, storno'd invoices, invoices of 0 lei (a voucher paid
    it all) and orders you sold yourself are left out; **Ignore** hides it for good.

  - **VAT limit warnings**: the invoices issued this year reach 80% of the **395,000 lei** VAT
    exemption limit (art. 310 Codul fiscal) or pass it; or the sales to consumers in other EU
    countries (eMAG BG, HU) reach 80% of **10,000 EUR = 46,337 lei** (all EU countries together)
    or pass it, this year or last: above it the VAT of the buyer's country applies to those sales.
    The 80% warnings have **Not now**; the passed ones stay for the year. Talk to an accountant.
  - **Reminders**: each reminder of Settings > General > **Reminders** shows from its *days
    before* until you press **Done**; a yearly or monthly one then moves to its next date.

**Click a to-do** to open what it is about: Orders showing only its invoice or the orders of the
payout (whatever their year), the delivered orders still waiting for a payout, or the bill in the
expense editor. Orders then shows **Only: ...** next to the filters; **✕** shows all orders again
(leaving Orders does too). In a payout to-do, clicking one invoice row shows just that order.

A new to-do also sends one phone notification (several at once are summed up in one).

## VAT limits and reminders

The **Dashboard** shows two meters for the year chosen at the top: the invoices issued in the year
(Jurnal de vânzări, in lei, stornos subtracted) against the 395,000 lei VAT exemption limit, and the
part sold to other EU countries (eMAG BG, HU) against the 46,337 lei EU distance sales limit, with
last year's figure next to it. Amber from 80%, red when passed.

**Settings > General > Reminders** keeps documents and deadlines: what, the date, whether it
repeats every year or every month or happens once, how many days before it should show, and notes.
Atelier starts with the **D212** (25 May, 30 days before) and **BNR's average EUR rate** (10 January)
reminders; add your own (certificate renewal, contracts, ...). Each one becomes a to-do in
Notifications (and one phone notification); **Done** closes it.

## eMAG payouts (paid dates)

eMAG pays out about twice a month, and its API has no payout data, so Atelier reads eMAG's account statement export:

1. In the eMAG portal open **Financiar > Plăți** and click the **Total** of a payout. This opens **Fișa de cont** filtered on that payout.
2. Click **Descarcă XLS**.
3. In Atelier, **Orders > Import eMAG payout** and pick the downloaded `.xlsx`.

Atelier shows each payout in the file with its date and total, and every row:

- **Card online / Revolving collections**: the eMAG order is marked **paid on the payout date** (a green dot next to the order's buttons in Orders). Rows whose order is not in Atelier are listed and left alone.
- **Card refunds**: recorded on the order as a refund.
- **eMAG invoices** settled in the payout (commission `C-MKTP-…` and others): tick the ones to add as expenses, dated on the payout day (they are paid by offset). Invoices already in Expenses are recognised and left out.

Cash on delivery, RoPay and voucher payments count like card payments. eMAG keeps one statement per eMAG company (Companie filter: HeyBlu FS, Dante International, and the HU/BG ones): export and import each. Groups eMAG settled inside its own companies, with no bank payout of their own, are marked **settled inside eMAG** and count on their last document date. They never replace a real payout an order already has (shown as **kept**), so the statements can be imported in any order.

A statement for a longer period (for example a whole year, without the payout filter) works too: every payout in it is imported. Rows not paid out yet are skipped. Importing the same file again changes nothing.

The **Taxes** page counts an order's income on its payout date once it is imported, otherwise on the order date, and says how many orders use each.

## Returns

When a customer asks eMAG for a return (refund or replacement), Atelier keeps it on the order: under
the status you see **↩️ Refund · New · reason** (orange while the return is still open). Click it
for the details: type, status, request date, products, the **reason**, the customer's note, the
refund amount and the return AWB, plus a link to the request in the eMAG portal. It follows the
request through every step (New, Acknowledged, Received, Finalized, Refused, Canceled) and the
notification for a new request includes the reason. The **Returns** filter at the top shows only
open return requests, or every order with one. Requests the customer has not finished filling in
are left out until they are sent.

eMAG's API sends the return reason only as a code. Atelier shows the text for the codes it knows
(the reasons customers have used so far); a new code shows as "reason code N" (its text is on the
request in the eMAG portal) and the add-on log lists it so it can be added.

## Paid or not

In Orders, every order has a dot before its buttons. **Red**: money is still expected, an eMAG
order waiting for its payout; or a returned / cancelled order whose invoice has no **storno** yet
(the invoice still counts as income for ANAF until it is cancelled). **Green**: nothing more is owed, which is one of: paid (eMAG paid it
out, or a payment was recorded); paid and then refunded; returned or cancelled before it was paid;
a voucher paid it all (0 lei invoice); paid on the spot (other platforms); a 2025 order from before
Atelier tracked payouts. Click the dot to see which, with the date and the payout.
The **Paid / Not paid** filter at the top lists only those orders.

## Delivery fees, vouchers and invoices

Every order keeps what the customer paid on top of the products: the **delivery fee** and any
**voucher** (a discount). eMAG orders get both from eMAG automatically; orders imported before
Atelier 1.22.0 are filled in over the next hours, a few at each sync. For other orders type them
in the order editor (**Delivery fee charged**, **Voucher / discount**). Orders shows them under the
price, with the invoice number when the order has an invoice (🧾).

Income (Dashboard, the Orders total, Taxes) is the **invoice amount** when the order has an
invoice, otherwise products + delivery fee − voucher: the amount the customer paid.

**StartCo invoices (2026)**: Atelier has no link to StartCo, so after you issue an invoice there,
open the order (**Edit**) and fill in **🧾 StartCo invoice**: the invoice number (e.g.
`F-AV-20260165`), its date and the amount in lei (leave it blank for what the customer pays; 0
when a voucher paid it all). Clearing the number removes the invoice. A number already on another
order is refused. After a return, issue the storno in StartCo and add its **Storno number** and
**Storno date** here: the order's dot turns green. Invoices Atelier issues itself (from 2027) are not edited here.

## Declared expenses

For the D212 only what ANAF sees counts. An expense is **declared** when it is in StartCo
(today: invoices received through e-Factura, and purchases you add there yourself, e.g. from
abroad). Only declared expenses count on the Taxes page; any other is shown as *not declared*
and left out, whatever its category.

- Expenses are linked to StartCo documents by **document number**: eMAG invoices by their
  number (C-MKTP-..., E-MKTP-...), other expenses by the **Document number** you type in the
  expense. Atelier has no StartCo connection (StartCo's API needs a paid plan): the 2026
  documents are copied in from StartCo's pages. **From 2027 Atelier keeps the books**: every
  approved expense with a document number (or an eMAG invoice) is declared.
- eMAG invoices marked *Paid by offset* are eMAG's own invoices to you (commission, fees,
  promotion) that eMAG took out of a payout instead of you paying them. They are declared like
  any other invoice once StartCo has them from e-Factura.
- An expense marked *no longer in StartCo* (removed there) is left out.
- The Taxes page shows **Declared income vs declared expenses** (income = orders with an
  invoice) and lists every expense left out, with the reason.

## Taxes (D212)

The **Taxes** page works out the figures for the yearly Declarația unică (D212) and prints them
in the order of ANAF's web form (anaf.ro/declaratii/duf). Pick the income year at the top right.
Filing stays manual: type the numbers into the form, generate its PDF and upload it in SPV by 25 May.

- **PFA (sistem real):** gross income defaults to the year's orders counted as income, each on
  its payout date when imported (else its order date) and at its invoice amount when it has one
  (else products + delivery fee − vouchers, see below), and deductible expenses to the year's
  **declared** expenses (see *Declared expenses*) with **Deductible for tax** ticked (by date), each limited by its type (see *Expense types and deduction limits*). Type your own totals when they differ, for example money actually received in the year.
  Add losses carried forward from earlier declarations. Atelier then works out:
  - CAS (25%, due from 12 minimum wages);
  - CASS (10% of the profit, topped up to 6 minimum wages unless your salary covers it);
  - the tax (10% of the profit after losses, CAS and CASS).
  A loss means no tax and no CASS; it is carried into the next year (at most 70% of a later
  profit can be offset).
- **Rental income:** add each property with your ownership share and each rental contract
  (tenant, contract and C168 numbers, start/end dates, monthly rent in RON or EUR). The year's
  gross rent is the rent due under the contract (counted on the start day of each month, and
  not on the end date itself: 15.02 to 15.04 is two months), or a total you type. Each owner declares their share: 20% flat expenses, 10% tax. A contract can
  override the property share (100 or 0 when one owner declares a whole contract).
- **CASS on rent and other income** (interest, dividends, crypto): due on a fixed base once the
  total reaches 6 minimum wages, even with a salary.
- **Print my D212 sheet / Print <co-owner>'s sheet:** the co-owner's sheet has only their share
  of the rent. Set the co-owner's name on the page, and your PFA details (main activity, office,
  registration certificate) in Settings.

The minimum wage used is the one in force on 1 January of the income year (4,050 lei for 2025
and 2026); change it on the page for later years. These are general rules worked out by Atelier,
not tax advice: check the figures against the form before filing.

## Invoices you issue (from 1 January 2027)

From 1 January 2027 Atelier issues the invoices (2026 stays in StartCo). Set it up once in
**Settings > Invoices & taxes**: the **PFA details** (name, CIF) and **Invoices you issue**
(registered office street, city, county, trade register number; IBAN and e-mail optional).

- **🧾 on an order** shows the invoice it would get: the lines from the eMAG order as the customer
  paid (products, delivery fee as *Transport*, vouchers as a discount), in the order's currency
  (RON, EUR for eMAG BG, HUF for eMAG HU, with the RON amount at the BNR rate), and the buyer from
  the eMAG billing details (a company with its fiscal code). Local orders take the buyer you type.
  **Issue invoice** gives it the next number of the year: series `F-AV-<year>`, numbers
  `F-AV-20270001`, `F-AV-20270002` ... one sequence per year, never reused.
- An issued invoice can be printed (*Save as PDF*), downloaded as **e-Factura XML** (UBL 2.1,
  CIUS-RO 1.0.1; not a VAT payer: category O with the art. 310 note), checked with **ANAF's
  validator** (sends the XML to ANAF's public check), or **cancelled**: a storno invoice with the
  next number and negative quantities, referring to the first one.
- **Issue the invoice by itself when a shipping label is made** (setting): after each eMAG AWB
  the order gets its invoice; if something is missing you get a notification and issue it by hand.
- Issued invoices count as income at their RON value (Taxes, registers, Jurnal de vânzări).
- Sending to ANAF e-Factura (within 5 working days) comes with the ANAF connection; until then each
  invoice shows *not sent yet*.

## Expense types and deduction limits

Each expense has a **Type, for tax** (in its editor), which decides how much of it counts as a
deductible expense under art. 68 of the Codul fiscal. Without a type, Atelier guesses one from the
category: services (eMAG fees, shipping), stocks (materials, packaging) or other, all fully deductible.

| Type | Counts |
|---|---|
| Stocks, services, office supplies, bank fees, training, local taxes on business assets, inventory items (under 5,000 lei), other | in full |
| Rent, utilities | the business share (default 100%, editable) |
| Car | 50%, or the business share you set (100% only in the cases the law lists) |
| Fixed assets (from 5,000 lei) | amortised: cost ÷ useful life (months, default 36) for each month from the month after purchase |
| Protocol | up to 2% of the base (gross income − the other deductible expenses) |
| Private scholarships | up to 5% of the base |
| Facultative / occupational pension, PEPP, voluntary health insurance | up to 400 EUR a year each |
| Sport subscription | up to 100 EUR a year |
| Professional association fees | up to 4,000 EUR a year |
| Mandatory professional contributions | up to 5% of the gross income |
| Investments (shares, bonds, ETFs via an authorised intermediary) | up to 400 EUR a year (check with your accountant) |
| Sponsorship, donations; income tax, CAS, CASS, fines; personal use; other not deductible | not deductible |

EUR caps use the **BNR average EUR rate** of the year, entered on the Taxes page (Rental income
panel); without it those types count nothing and the Taxes page warns. The Taxes page lists the
deductible expenses by type, with what was paid, what counts and the cap. The payments register
still shows the full amount paid.

Until 2026 an expense counts only when it was in StartCo or e-Factura; **from 2027 every approved
expense with a document number counts** (Atelier keeps the books).

## Registers (PFA, sistem real)

The **Taxes** page has a **Registers** panel for the year shown, with **Print** (choose *Save as
PDF*) and **CSV** (for Excel) for each:

- **Registrul-jurnal de încasări și plăți** (cod 14-1-1/b): every amount collected and paid in
  the year, by date, numbered, in Încasări / Plăți columns split into *Numerar* and *Bancă*, with a
  total for each month and for the year.
  - Collections: each order counted as income, at its invoice amount, on the day the money came
    (the eMAG payout date, otherwise the order date). The document is the eMAG payout
    (*Aviz plată eMAG ...*) or the invoice; an amount in EUR or HUF is noted in the explanation.
    eMAG orders are *Bancă*; other orders too unless marked paid in cash.
  - Payments: every declared expense (deductible or not; not while it waits for approval, not
    rejected), with its document and supplier. eMAG commissions taken out of a payout are payments
    of their own, so the invoices stay at their full value.
  - The panel checks that the collections equal the gross income on the Taxes page.
- **Registrul de evidență fiscală**: venit brut, cheltuieli deductibile (split into fully and limited deductible, by type) and
  venit net anual or pierdere: the same figures as the D212 above, filled once a year.
- **Jurnal de vânzări**: the invoices issued in the year, by invoice date, with cancellations
  (storno) as their own rows and the date each invoice was collected.

The headers use **PFA details** in Settings > Invoices & taxes (name, CIF, registered office). Each
expense has a **Supplier** and **Paid by** (bank or cash). Have your accountant check the layout
once; the registers are kept by you (not filed with ANAF).

## Packaging (EPR)

You pack your products yourself, so the boxes, tape and filler you ship are packaging you place on
the market (Legea 249/2015). Romania has no small-producer threshold: a declaration to AFM
(Fondul pentru mediu, filed on online.afm.ro) every month by the 25th of the next month, also
when nothing is owed, with the yearly packaging contribution in the December one.

- **Packaging kits:** what one parcel is packed in, in grams per material (paper & cardboard,
  plastic, glass, steel, aluminium, wood). Weigh one complete kit. Each product picks its kit in
  the product editor (Packaging kit); products without one use the default kit, and a pack without
  one uses the biggest kit of its products. An order is one parcel, in the biggest kit among its products.
- **Which orders count:** Shipped, Delivered and Returned orders (the parcel left), by order date.
  Channels sold without packaging (default: Local) are left out. eMAG BG and HU orders are listed
  apart: packaging sent abroad is registered in each country (Hungary: MOHU), not to AFM.
- **Monthly table:** parcels and kg per material for each month, the due date, and a
  **Mark filed** button (date, registration number).
- **Yearly contribution (estimate):** paying AFM directly, without an OIREP: the AFM rate
  (default 2 lei/kg) on the part of each recycling target you did not meet (defaults: paper &
  cardboard 75%, plastic 50%, glass 70%, steel 70%, aluminium 50%, wood 25%). Rate and targets can
  be changed. Confirm the figures with your accountant.
- **Reminders:** set the first month you report (once you are registered on online.afm.ro). From
  then on a notification comes on the 18th, the 23rd and the 25th, and once after the due date,
  until the month is marked filed. It says where to file: https://online.afm.ro. Atelier does not file the declaration itself (AFM has no API;
  it is signed with your qualified certificate on online.afm.ro).
- **How to file:** the Packaging page shows a box for the next month to declare: log in with
  "Intră în cont – Certificat digital" (press the grey Certificat digital button first and pick
  the certificate), open "declarație obligații Fond mediu", enter Luna and Anul, and on the
  Ambalaje tab add one line per material (Adaugă, Material, kg in Introdus). The box lists the
  eTAX material names (hârtie/carton, plastic, ...) and the kg to type. Type 0 in "Transferat către
  OTR", the "prin OTR" columns and the four "Ambalaje primare nereutilizabile" cells (eTAX refuses
  empty ones); "Reciclare individual" and "Alte metode individual" fill themselves. eTAX keeps whole
  kilograms only, so a material under 0,5 kg gets no line. Submit with "Salvează și descarcă",
  sign the downloaded PDF with your certificate and upload it with "Încarcă".
  The money is due once a year, with the December declaration.
- **Electrical equipment and batteries:** you are their producer for electrical parts you import
  (also from another EU country, e.g. Alibaba or Bambu Lab) and for lamps you build; parts bought
  from a Romanian seller are declared by that seller. Under "Electrical parts" link each part to its
  inventory item (or to products), with its weight without battery, the battery type and weight
  (a CR2032 is about 3 g) and the WEEE category. Atelier counts every unit sold (all channels) per
  month and country. Register as a producer of EEE and batteries first (ANPM), then set "First
  month you report EEE and batteries": the How to file box then adds the EEE and Baterii figures.

## Settings tabs

Settings is split into tabs: **General** (rates, income statuses), **Pricing & fees** (Genius
and Trendyol bands), **eMAG & shipping** (working hours, vacation mode, eMAG sync, labels,
printer), **Invoices & taxes** (invoices, e-Factura, PFA details) and **Data & backups**.

## ANAF e-Factura from Atelier (being built)

Settings > Invoices & taxes > Invoices has **Send invoices to ANAF e-Factura from Atelier**,
off by default. Atelier does not issue invoices itself yet, so nothing is uploaded, on or off;
StartCo keeps uploading your invoices until you switch over.

### Connect Atelier to ANAF (once)

1. Give your SPV account API rights (once, new SPV portal from 2026): anaf.ro > Servicii online >
   **Înregistrare dezvoltatori aplicații** > Înregistrare pentru API-uri > **Adăugare utilizator
   pentru API-uri** (SPV user name, e-mail, then the e-mail code; no certificate needed).
2. Log in to SPV: **Servicii > Profil OAuth** > Înregistrare aplicație nouă: name "Atelier",
   Servicii SPV **e-Factura**, Callback URL 1 the Home Assistant address Atelier shows in
   Settings > Invoices & taxes (your Home Assistant https address + `/<atelier panel>/anaf/callback`)
   and Callback URL 2 `https://localhost/atelier-anaf`, then **Generează Client ID**. Click the
   application for the Client ID and Client secret. Callbacks cannot be edited later: to add one,
   register a new application and use its Client ID and secret.
3. In Home Assistant: Settings > Apps > Atelier > Configuration, paste the **ANAF client ID** and
   **ANAF client secret**, save and restart the app.
4. In Atelier: Settings > Invoices & taxes, type your **CIF** in PFA details, start vToken
   (certSIGN) and click **Connect to ANAF**. Log in with the certificate in the tab that opens.
   - With the Home Assistant callback (default when Home Assistant is opened over https, e.g.
     Nabu Casa): ANAF sends the tab back to Home Assistant, Atelier opens there and finishes the
     connection by itself; the code is removed from the address bar.
   - With the localhost callback: the tab lands on `https://localhost/atelier-anaf?code=...`, which
     does not load: copy the address and paste it into Atelier straight away (ANAF accepts the
     code for about 60 seconds).

   **Check the connection** then asks ANAF for your e-Factura messages. If ANAF answers
   `error=access_denied`, it refused the login itself (no code was issued): cancelled login, a
   different certificate than the SPV account's, or no API rights on that account yet.

The **ANAF** light in the sidebar shows the connection: green connected, amber not connected
(or ending within 30 days), red when a renewal or the check failed. It stays hidden until the
client ID is set. Click it to open this tab.

The person who logs in needs SPV rights on the PFA's CIF (as for StartCo's e-Factura link).
The tokens stay on the Home Assistant box (`/data/anaf-token.json`); the access (90 days) is
renewed a week before it ends and each renewal brings a new 365-day refresh token, so the
connection keeps going. A notification asks you to connect again if a renewal fails.

## Label printer

Plug a 4x6 USB thermal label printer (tested model: Y813BT) into the Home Assistant box
and switch it on, then restart this app. It appears as `/dev/usb/lp0`; change
`printer_device` only if your printer shows up elsewhere. In Atelier open
**Settings > Label printer** and press **Print test label**. If the printer is plugged in
after the app started, restart the app so it gets access to it. **Print test PDF** checks
the path eMAG labels take (PDF to image): the black square must print black.

### Printing through a computer (Bluetooth)

If the printer is paired with a Windows computer over Bluetooth instead of plugged into
Home Assistant, install the **Atelier print relay** on that computer (folder
`atelier/pc-print-relay` of this repository: run `install.ps1`). It prints an address and
a key; put them in this app's Configuration as `printer_device` (e.g.
`http://192.168.1.20:8732`) and `printer_key`, then restart the app. Every label (AWB,
reprint, tests) then goes to the computer, which passes it to the printer. The computer
must be on and awake, in Bluetooth range of the printer; otherwise Atelier says the
printer is not reachable and the label can be reprinted later. Give the computer a fixed
address in your router. Set `printer_device` back to `/dev/usb/lp0` to print over USB again.

The relay also adds **Send to > Atelier label printer** to the right-click menu of files
on the computer, for printing any PDF on the label printer (one 4x6 label per page).

## eMAG shipping labels (AWB)

1. In Atelier open **Settings > Shipping labels**: pick your courier account and pickup
   address (both come from your eMAG account; one pair per eMAG country), fill in the
   sender name and phone, and save. Labels for BG/HU orders are created through that
   country's eMAG, with the cash-on-delivery amount in its currency (EUR / HUF).
2. In **Orders**, eMAG orders have a 📦 button. It reads the order from eMAG and shows the
   courier details, a suggested weight (products' material weight + 0.2 kg) and, for cash
   on delivery, the amount the courier will collect with its breakdown. Check that amount
   against the order on eMAG and tick the box.
3. **Create AWB & print** books the courier on eMAG and prints the A6 label on the label
   printer. The button then turns into 🏷️ **Reprint**, which never creates a second AWB.

If printing fails, the AWB still exists on eMAG; fix the printer and use Reprint.

When eMAG refuses a label, **Settings > eMAG sync > Last eMAG
calls** shows the exact request and answer (customer details hidden): copy it to eMAG
support.
Shipping updates for these AWBs are followed automatically. The 📦 button is hidden for
orders that already have an AWB number and refuses orders that eMAG already shows as
finalized, since they already have a label.

### Locker drop-off or courier pickup

The label window (📦) has **I drop this parcel off at a locker myself**, ticked from your
setting (Settings > Shipping labels). Untick it for one order to have the courier pick that
parcel up from your pickup address instead; your setting stays as it is. If eMAG refuses locker
drop-off for an order, the window unticks it for you: click Create again. Orders with courier
pickup show **🚚 Courier pickup** under the status (orange until the parcel is shipped) and a line
in their notes.

### Automatic labels

**Settings > Shipping labels > Make labels automatically for new eMAG orders** (off by
default): every new eMAG order gets its AWB made and printed without a click, as if you
pressed **Create AWB & print** with the suggested weight. This books the courier.

- Only orders that arrive while it is on, and only inside working hours (with your computer
  on, if you chose *Only while my computer is on*). An order arriving outside them waits and
  gets its label when they start (for up to 5 days); Settings > Shipping labels lists the
  waiting ones.
- An order is left to you, with a notification saying why, whenever anything is uncertain:
  details missing for the courier, a product without its weights (material, inventory
  materials), an order no longer New / In progress, or eMAG refusing the label. An order that
  already has a label (made in Atelier or in the eMAG portal) is skipped quietly.
- Cash on delivery orders only with **Also for cash on delivery** ticked; the amount is the
  one the label dialog suggests (products + shipping - vouchers).
- If you drop parcels off at a locker yourself but eMAG does not allow that for an order
  ("The drop-off in locker option is not available for this order"), the label is made at once
  with **courier pickup** instead: the courier collects the parcel from your pickup address.
  The notification says so, and the order shows **🚚 Courier pickup · have it ready** under its
  status plus a line in its notes.
- One attempt per order; only "eMAG not reachable" is retried (3 times). If Atelier stops in
  the middle of making a label, it does not try again (the courier may be booked) and asks you
  to check the order.
- You get a notification for each label made (AWB number, weight, printed or waiting).

### Known limits

- Shipping updates come from eMAG's AWB records. For AWBs created in the eMAG portal they
  appear only if eMAG reports the AWB on the order; AWBs created from Atelier are always
  followed. The add-on log shows which order fields eMAG sends ("order fields seen").
- Invoices are not part of this version.
