# Changelog

## 1.50.0 (2026-12-18)

- Packaging page: electrical equipment and batteries. Mark inventory items (LED tea lights, LED kits) or lamp parts as electrical parts with their weight, battery type and WEEE category, and whether you declare them (imported, also from the EU, or built by you; not when bought in Romania). Atelier counts every unit sold per month and country, shows the kg of EEE and batteries, and once you set the first month you report them, the How to file box adds the EEE and Baterii figures.

## 1.49.0 (2026-12-18)

- Packaging How to file box fixed after the first real filing: submit with Salvează și descarcă, sign the PDF, upload it with Încarcă; type 0 in the OTR and Ambalaje primare nereutilizabile cells (eTAX refuses empty ones); materials that round to 0 kg get no line.

## 1.48.0 (2026-12-18)

- Packaging: a How to file box for the next AFM month to declare, with the eTAX steps (certificate login, Luna and Anul, Ambalaje tab) and, per material, the eTAX material name and the kg to type in Introdus. eTAX keeps whole kilograms only.

## 1.47.0 (2026-12-17)

- eMAG outages no longer flood you with notifications: when eMAG itself has trouble (HTTP 502/503/504, timeouts, cannot be reached), you get one eMAG sync problem notification only if it lasts 20 minutes, whatever the error text, and one working again when it is back. Problems you must fix (login, IP whitelist) still notify at once.

## 1.46.0 (2026-12-17)

- The AFM packaging reminder now says where to file: https://online.afm.ro (eTAX, signed with your certificate). The Packaging page links to it too.

## 1.45.0 (2026-12-17)

- The Printer light no longer turns red for a single missed check: the Bluetooth printer often drops for about a minute and comes back by itself. It shows not connected only when two checks in a row fail (about two minutes); the check after each label still reacts to a single drop.

## 1.44.0 (2026-12-17)

- After each label the printer is checked again for 2.5 minutes. The print relay only knows it handed the label to the printer over Bluetooth, so if the printer drops off right after, the label may not have come out: one Label may not have printed notification names the AWB, so you can check and press Reprint on the order.

## 1.43.0 (2026-12-16)

- Parcel tracking knows GLS (eMAG Hungary Pactic GLS labels): its 10-digit numbers were taken for Packeta and showed AWB not found. Atelier now uses the courier eMAG names for the label and follows GLS parcels through the AWB statuses eMAG reports (GLS has no open tracking), like FAN Courier; the link opens GLS tracking.

## 1.42.0 (2026-12-16)

- A returned or cancelled order whose invoice has no storno stays red (the invoice still counts as income for ANAF) until the storno is added: issue it in StartCo, then open the order (Edit) and fill in Storno number and Storno date under the StartCo invoice. The dot says which invoice needs it.

## 1.41.0 (2026-12-16)

- Orders: every order now has a payment dot, in two colours only. Red while money is still expected (an eMAG order waiting for its payout), green when nothing more is owed: paid, paid and refunded, returned or cancelled before it was paid, a voucher paid it all, paid on the spot, or a 2025 order from before payouts were tracked. Click the dot to see which. The grey dot and orders without a dot are gone.

## 1.40.0 (2026-12-16)

- StartCo invoices can be typed into the order editor: invoice number, date and amount in lei (blank amount = what the customer pays). Atelier has no link to StartCo, so after you issue an invoice there, open the order (Edit) and type it in; a blank number removes it. The 15 invoices StartCo issued on 12 December were copied onto their orders.

## 1.39.0 (2026-12-16)

- Printer light in the sidebar, next to eMAG and ANAF: green when the computer is on and the printer answers, red when the computer is on but the printer does not answer (off or out of Bluetooth range) or the print relay is stopped, grey when the computer is off or asleep. The print relay now checks the printer every minute (update it on the computer). To tell a stopped relay from a computer that is off, choose an entity of the computer in Settings > Label printer (e.g. from System Bridge).

## 1.38.0 (2026-12-16)

- If labels wait 30 minutes because the printer does not answer (computer asleep, print relay stopped, printer off or out of Bluetooth range), you get one Labels waiting for the printer notification, counted in the Notifications number. Labels held back only by working hours do not raise it.

## 1.37.1 (2026-12-15)

- Low stock and out of stock warnings count in the Notifications number again: they arrive unread, like returns and problems.

## 1.37.0 (2026-12-15)

- Notifications count only what needs you: open to-dos (bills to approve, invoices to mark collected, reminders, VAT warnings) and unread returns and problems (eMAG sync, ANAF, labels or invoices not made). Shipping updates, new orders, stock and the like are still kept on the page but arrive read. The count in the sidebar is a bigger number, also on the phone.

## 1.36.0 (2026-12-14)

- VAT limits on the Dashboard: invoices issued in the year against the 395,000 lei VAT exemption limit (art. 310), and sales to other EU countries (eMAG BG, HU) against the 10,000 EUR (46,337 lei) EU distance sales limit, this year and last. Notifications warns from 80%. Reminders (Settings > General): documents and deadlines with a date, repeating every year or month or once, shown as a to-do from N days before until you press Done (a repeating one moves to its next date). The D212 (25 May) and the BNR average EUR rate (10 January) are there already.

## 1.35.1 (2026-12-14)

- An invoice of 0 lei (a voucher paid the whole order) has nothing to collect: no overdue to-do, it does not count as waiting for an eMAG payout, and Orders shows no not-paid dot for it.

## 1.35.0 (2026-12-14)

- New to-do: an eMAG order invoice not collected 30 days after it was issued (returned orders: cancel it with a storno). It closes by itself when you import the eMAG payout that pays the order. Clicking a to-do now opens what it is about: Orders filtered to just its invoice or the orders of the payout (also from 2025), the orders still waiting for a payout, or the bill. The filter shows as Only: ... in Orders, the x shows all orders again.

## 1.34.0 (2026-12-14)

- Atelier issues its own invoices from 1 January 2027: the 🧾 button on an order shows the invoice it would get (lines from the eMAG order in its currency, delivery fee, voucher, buyer from the eMAG billing data) and issues it with the next number of the year (F-AV-20270001 ...). Print or save it as PDF, download the e-Factura XML (UBL CIUS-RO, checked against ANAF), ask ANAF's validator, or cancel it with a storno invoice. Optionally the invoice is issued by itself when the shipping label is made. Seller details in Settings > Invoices & taxes. Sending to ANAF comes with the ANAF connection.
- New expense type Cheltuială nedeductibilă (alta), for business payments the law does not allow to deduct (as in StartCo).

## 1.33.0 (2026-12-14)

- PFA registers on the Taxes page, for the year shown: Registrul-jurnal de încasări și plăți (every collection and payment by date, cash or bank, with month and year totals), Registrul de evidență fiscală (gross income, deductible expenses by category, net income, the same figures as the D212) and Jurnal de vânzări (invoices issued). Each one prints (Save as PDF) or downloads as CSV for Excel. Expenses get a Supplier and Paid by (bank or cash) field, and PFA details a Name of the PFA for the register headers.
- Every expense gets a type for tax (art. 68 Codul fiscal) and counts only as far as the law allows: stocks, services and the like in full, a car at 50% (or a business share you set), protocol up to 2% of the base, pension, health insurance and sport up to their EUR caps, fixed assets from 5000 lei amortised over their useful life, sponsorship and taxes not at all. The Taxes page shows the deductible amount by type and the fiscal register splits fully and limited deductible expenses. From 2027 every approved expense with a document number counts for tax (Atelier keeps the books).

## 1.32.0 (2026-12-14)

- Notifications page (bell in the sidebar, with a red count): every phone notification from Atelier is kept there as a message, unread until you read it, and work that needs you stays as a to-do until it is done, then closes by itself. To-dos: bills to approve (eMAG invoices added by a payout import now wait for your approval and count on the Taxes page only once approved; Reject keeps them as not deductible), the collection to record after each eMAG payout (one click marks its invoices collected on the payout date), and a reminder to import the eMAG payout when none came for 16 days while delivered orders wait.

## 1.31.0 (2026-12-14)

- StartCo connection removed: StartCo enables its API only on a paid plan, so the StartCo API key option, the StartCo light, the invoice settings and 🧾 button for StartCo invoices and Check in StartCo on Expenses are gone. Nothing in your data changes: the invoices and expense links copied from StartCo stay and still count on the Taxes page. Atelier will issue invoices itself with e-Factura.

## 1.30.0 (2026-12-14)

- ANAF light in the sidebar, next to Home Assistant, eMAG and StartCo: green when connected, amber while not connected or when the connection ends within 30 days, red when a renewal or the check failed. Click it to open Settings > Invoices & taxes.
- Connect to ANAF can come back to your Home Assistant address (https://<home>/<panel>/anaf/callback, registered as a callback of the ANAF application) and finish by itself, with no copying; the localhost copy-paste stays as the other choice. An ANAF refusal (access_denied) is now explained.

## 1.29.1 (2026-12-14)

- Connect to ANAF: the steps now follow the new SPV portal (Adăugare utilizator pentru API-uri, then Servicii > Profil OAuth).

## 1.29.0 (2026-12-14)

- Connect to ANAF (Settings, Invoices and taxes): Atelier can now connect to ANAF for e-Factura with your own registered application (client ID and secret in the add-on Configuration) and one certificate login. The access renews by itself and keeps the connection going; Check the connection asks ANAF for your e-Factura messages of the last day. PFA details get a CIF field. Nothing is uploaded yet.

## 1.28.0 (2026-12-14)

- Settings is split into tabs (General, Pricing and fees, eMAG and shipping, Invoices and taxes, Data and backups); the last tab you used is remembered. The dashboard chart now uses the full width, with a lei scale and grid lines, the Net line that was missing, and values when you hover a bar. Settings, Invoices: a Send invoices to ANAF e-Factura from Atelier switch, off by default (nothing is sent yet: the ANAF connection comes next).

## 1.27.0 (2026-12-14)

- New Packaging page for EPR (packaging placed on the market). Packaging kits in grams per material, picked per product; every shipped order counts as one parcel. Monthly kg per material for the AFM declaration (Romania), eMAG BG and HU listed apart, the yearly contribution estimate (2 lei per kg on the unmet recycling targets) and a Mark filed button. Once you set the first reporting month, a notification reminds you on the 18th, 23rd and 25th until the month is marked filed.

## 1.26.1 (2026-12-13)

- Taxes: a rental contract that ends on its monthly payment day (for example 15.02 to 15.04) no longer counts an extra month of rent on the end date.

## 1.26.0 (2026-12-13)

- Taxes: only declared expenses count (in StartCo, so from e-Factura or added there by you). Atelier links expenses to StartCo by document number every hour (read only), marks the rest not declared, and the Taxes page compares declared income with declared expenses and lists what was left out.

## 1.25.2 (2026-12-13)

- Stock: a separate Out of stock notification when a product reaches 0 on eMAG, even when it was already low.

## 1.25.1 (2026-12-13)

- Tracking: FAN Courier parcels (13-digit AWB numbers) no longer show AWB not found. They follow the AWB status eMAG reports, move to Shipped and Delivered by themselves, and link to the FAN Courier tracking page.

## 1.25.0 (2026-12-13)

- Product stock: Atelier shows the eMAG stock of each linked product (RO, BG and HU share it), lets you change it and sends it to eMAG, warns when it is at 3 or fewer (Settings), and puts the pieces back on eMAG when an order is cancelled before it was shipped.

## 1.24.0 (2026-12-13)

- Labels: the label window has a per-order choice between dropping the parcel off at a locker yourself and courier pickup. When eMAG does not allow locker drop-off for an order, automatic labels now make it with courier pickup at once (instead of leaving it to you), and such orders show a Courier pickup line and a note.

## 1.23.2 (2026-12-12)

- Returns: the return parcel AWB number now shows in the return details (eMAG gives only a courier reservation, so Atelier reads its AWB once).

## 1.23.1 (2026-12-12)

- Returns: the reason now shows as text (the eMAG API only sends a code; Atelier knows the codes seen so far, e.g. 'Am gasit produsul la un pret mai bun, la un alt magazin'), with the full reason path in the details. The return AWB is found where eMAG puts it, and the details show what eMAG keeps from the refund.

## 1.23.0 (2026-12-12)

- Returns: eMAG return requests now show on their order, under the status (type, status and the customer's reason; orange while open). Click for the details: reason, customer note, refund, return AWB and a link to the request in the eMAG portal. A new Returns filter lists the open return requests, and the new-return notification includes the reason.

## 1.22.2 (2026-12-09)

- Orders: the paid dots sit in one straight column, whatever buttons an order has.

## 1.22.1 (2026-12-09)

- Orders: whether an order is paid is now a dot before its buttons (green paid, red still waiting for the eMAG payout, grey refunded; click it for the date and payout) instead of the line under the status, and a new Paid / Not paid filter lists only those orders.

## 1.22.0 (2026-12-09)

- Orders keep what the customer paid on top of the products: the delivery fee and vouchers. eMAG orders get them automatically (older eMAG orders are filled in over the next hours, a few at each sync); for other orders type them in the order editor (Delivery fee charged, Voucher / discount). An order can also hold its invoice. Income on the Dashboard, the Orders total and the Taxes page now count the invoice amount when the order has one, else products + delivery fee - vouchers, so they match your invoices.

## 1.21.2 (2026-12-09)

- eMAG payout import: an order that already has a real payout keeps it. A group eMAG settled inside its own companies no longer replaces the payout date, whatever order you import the statements in (the preview shows it as kept).

## 1.21.1 (2026-12-09)

- eMAG payout import reads the full account statement: cash on delivery, RoPay and voucher payments now mark orders paid too, several payments for one order add up, and collections eMAG settled inside its own companies (no bank payout of their own) count on their last document date. Rows not cleared yet are skipped.

## 1.21.0 (2026-12-09)

- Import eMAG payouts on the Orders page: in the eMAG portal open Financiar > Plăți, click a payout's total and use Descarcă XLS, then Import eMAG payout in Atelier and pick the file. Atelier shows what it will do, then marks each order in that payout as paid on the payout date (💰 under the status), records refunds, and can add eMAG's invoices settled in the payout (commissions and others) as expenses dated on the payout. The Taxes page now counts an order's income on its payout date once imported, else on the order date. Importing the same file again changes nothing.

## 1.20.0 (2026-12-09)

- New Taxes page for the yearly Declarația unică (D212). It works out the PFA in sistem real (income from your orders, deductible expenses, losses carried forward, CAS, CASS and the 10% tax) and rental income (properties with ownership shares, rental contracts, 20% flat expenses, 10% tax, CASS on rent and other income). Pick the year at the top right. The Print buttons make a sheet laid out like the ANAF form for you, and one for the co-owner with only their share of the rent. Expenses get a "Deductible for tax" tick (on by default), and Settings has the PFA details printed on the sheet.

## 1.19.0 (2026-12-08)

- Invoices with StartCo: add your StartCo API key in the app Configuration, choose the series in Settings > Invoices and tick Issue the invoice when the shipping label is made. Each eMAG order then gets its invoice (in RON, EUR or HUF, lines at 0% VAT) as soon as its label is made, attached to the eMAG order. The 🧾 button in Orders shows the invoice or issues it for orders that already had a label. A StartCo light under eMAG (bottom left) turns red when StartCo cannot be reached.

## 1.18.0 (2026-12-06)

- eMAG connection light under Home Assistant (bottom left): green while Atelier can reach eMAG, red when the last check failed or no check ran for a while (hover it to see why, click it to open Settings). Checked every minute.

## 1.17.5 (2026-12-05)

- eMAG BG / HU prices in RON again: the National Bank of Romania moved its exchange rate file to curs.bnr.ro, so Atelier found no rate and saved those orders at 0 RON. Atelier now uses the new address, and orders saved at 0 because of this are priced automatically at the BNR rate (an order whose price you set by hand is left alone).

## 1.17.4 (2026-12-05)

- Atelier could not reach Home Assistant at all: the app started without its access token (and without the time zone), so phone notifications were silently not sent and working hours ran 2 hours late. Both are now read from where Home Assistant keeps them for the app; the log shows where they came from.

## 1.17.3 (2026-12-05)

- Working hours time zone, second try: 1.17.2 still could not use Home Assistant time zone inside the app. Atelier now also reads the zone file directly and, for Romania, Bulgaria and Hungary, falls back to built-in summer/winter time rules, and the log says which one it used.

## 1.17.2 (2026-12-05)

- Working hours now follow Home Assistant time zone. The app clock was on UTC (2 hours behind Romania), so working hours opened and closed 2 hours late: on Saturday at 12:11 they still looked closed and the automatic labels kept waiting. Settings > Working hours now also shows the time Atelier uses.

## 1.17.1 (2026-12-05)

- The version history is no longer listed at the bottom of Settings: press the version number next to Atelier (top left) to see it.

## 1.17.0 (2026-12-05)

- Automatic labels: turn on Settings > Shipping labels > Make labels automatically for new eMAG orders, and each new order gets its AWB made and printed without a click. Only inside working hours (with your computer on, if you chose that); an order arriving outside them waits until they start. An order is left to you, with a notification saying why, whenever anything is uncertain: details missing for the courier, a product without its weights, a label already made, an order no longer New / In progress. Cash on delivery only if you also tick Also for cash on delivery. One attempt per order. AWB creation now uses only the request form eMAG accepted (one AWB under data, order id as text); the other forms tried in 1.16.x are gone.

## 1.16.3 (2026-12-05)

- AWB creation: every order id format was refused, so the problem is how the request is wrapped, not the id. eMAG documents the AWB fields as the request itself (one AWB), while Atelier sent them as a list. Atelier now sends one AWB, and while eMAG answers that the order id does not exist it tries the other forms (without a wrapper, as a list; id as text, number or between apostrophes), each once. A refused request creates nothing. The log says which form worked.

## 1.16.2 (2026-12-05)

- AWB creation: the order id is now sent between apostrophes ('584844540'), as eMAG support asked; the plain id was still refused with Order id does not exist. If eMAG refuses that too, Atelier tries the plain text id and then the number, each once (a refused request creates nothing), and the error lists every answer.

## 1.16.1 (2026-12-04)

- Safeguards after the AWB order id problem: eMAG ids in label requests (order, locker, pickup address) are always sent as text, locked in by tests, including a test of the whole /awb/save request shape. If eMAG still answers that an order id does not exist, Atelier retries once with the id written the other way (a refused request creates nothing, so no second courier can be booked) and logs which way worked. New Settings > eMAG sync > Last eMAG calls: the last requests to eMAG and its answers, customer details hidden, ready to copy to eMAG support.

## 1.16.0 (2026-12-04)

- Working hours can now follow your computer (Settings > Working hours > Only while my computer is on): while the computer with the print relay is off or asleep, Atelier counts as outside working hours, so nothing prints, no courier is booked and notifications can wait. New print queue: a label that cannot print (computer off, printer off, outside working hours) waits and prints by itself, in order, as soon as it can; Settings > Label printer lists the waiting labels. AWB creation fixed: eMAG wants the order id sent as text, as their support confirmed; with a number it answered "Order id does not exist". The customer locker is sent again too.

## 1.15.0 (2026-12-04)

- Labels can now print on a printer paired with a Windows computer over Bluetooth: install the Atelier print relay on the computer (atelier/pc-print-relay, install.ps1), then set printer_device to the address it shows (http://...:8732) and printer_key to its key in the app Configuration. AWB labels, reprints and the printer tests all go there; Settings > Label printer shows whether the computer is reachable.

## 1.14.6 (2026-12-04)

- AWB creation: the request now matches what eMAG documents and what working integrations send. The locker is no longer sent separately (eMAG takes it from the order, as in the eMAG portal) and an empty customer postcode is left out instead of being sent blank. If eMAG still refuses, the add-on log also shows the order type, completeness and delivery mode.

## 1.14.5 (2026-12-04)

- AWB creation: eMAG requires the sender town and street even when a pickup address is chosen, and Atelier was sending them empty. They are now taken from your eMAG pickup address. If eMAG still refuses a label, the add-on log shows the full request (without the customer details) to find out why.

## 1.14.4 (2026-12-04)

- Creating an AWB for an order that is still New on eMAG failed with "Order id does not exist" (eMAG makes labels only for orders in progress). Atelier now acknowledges the order on eMAG first, then makes the AWB; the label dialog says so.

## 1.14.3 (2026-12-04)

- Orders list: the order note is shown under the products (it was a "note" pill you had to hover), and the customer phone is shown under the contact, as a link you can tap to call. New eMAG orders keep the phone, open orders imported before get theirs filled in from eMAG, and older orders with the phone typed in the contact ("Name | phone") show it the same way. The order editor has a new Phone field, and search finds orders by phone.

## 1.14.2 (2026-12-04)

- Phone notifications (new orders, parcels, returns) are now sent as high priority, so Android shows them right away instead of holding them back while the phone is idle.

## 1.14.1 (2026-12-04)

- Parcel tracking with many AWBs at once: numbers you just added are checked first, in quick batches of 25 (a few minutes for 150 instead of hours), so they no longer sit at "checking AWB". Couriers keep the history for a few months only, so an AWB the courier no longer knows on an order that is already Delivered, Returned or Cancelled now shows as "old AWB - no courier history" instead of an error, and is not asked about again.

## 1.14.0 (2026-12-04)

- The label weight is now calculated from the order: the material weight of each product, plus the inventory materials it uses (e.g. a tea light) by their new Weight per unit field in Inventory, plus one box - the heaviest Packaging weight (new product field) among the products, or the box weight in Settings > Shipping labels (200 g by default). It is rounded up to 10 g, the label dialog shows how it adds up and what is missing, and each product card shows its parcel weight.

## 1.13.0 (2026-12-04)

- **Working hours** (Settings > Working hours), separate for weekdays and weekends. Outside them Atelier still checks eMAG, imports orders, moves statuses and follows parcels, but makes no noise and calls no courier: no AWB is made and nothing is printed unless you press the button again to do it anyway, new orders are acknowledged on eMAG only when working hours start, and notifications can be kept and sent as one summary in the morning.
- **Vacation mode** (Settings > Vacation mode) sets the stock of all your eMAG listings to 0 and remembers it; ending it puts the stock back (listings whose stock you changed meanwhile are left as you set them).

## 1.12.0 (2026-12-04)

- Order status now follows how you work: a new eMAG order is **Pending** until it is acknowledged - by you on eMAG, or right away by Atelier when "Acknowledge new orders automatically" is on, so it skips Pending - and then **In Progress**; making the label in Atelier also moves it to In Progress. eMAG "Finalized" no longer means Shipped: an order becomes **Shipped** only when the courier has the parcel (the AWB tracking sees it handed over, e.g. dropped in the easybox). Orders are still never moved backwards.
- New **Check product matching** in Settings > eMAG sync: it reads your eMAG listings and shows which Atelier product the orders of each listing will go to (matching is by codes, never by names), and lets you link the ones that do not match. A product can now hold several eMAG part numbers, comma-separated.

## 1.11.0 (2026-12-04)

- Parcel tracking now also follows Packeta parcels (Hungary, 10-digit numbers) besides eMAG Courier / Sameday ones; the courier is recognised from the number.
- The parcel status under each order is shown in full (it was cut off with "…"), with an icon for in-locker, delivered, failed and returning parcels.

## 1.10.1 (2026-12-04)

- Layout: the app now uses the full width of the screen, long product and contact names wrap instead of pushing the edit/delete buttons off-screen, and those buttons stay pinned to the right of the Orders table. On phones the menu moves to a bottom bar, tables show each row as a card, and dialogs fit the screen.

## 1.10.0 (2026-12-04)

- Parcel tracking: type the AWB number in the order editor (labels made in Atelier fill it in by themselves) and Atelier follows the parcel with the courier (eMAG Courier / EasyBox and Sameday AWBs). The courier status shows under the order status in Orders - click it for the full history - and the order moves to Shipped and Delivered by itself. Notifications for deliveries, failed delivery attempts, parcels waiting in a locker and parcels coming back.

## 1.9.0 (2026-12-04)

- Orders that were already on eMAG before the sync started can now be followed too: link an order you entered by hand with the new eMAG order # field in the order editor, or add an eMAG order to Atelier by its number in Settings > eMAG sync. Linked orders follow eMAG (cancellations, returns, refunds), and shipped cash-on-delivery orders are marked Delivered once eMAG reports the cash as collected.
- The shipping label button refuses orders eMAG already shows as finalized, so a second courier is never booked by mistake.

## 1.8.0 (2026-12-03)

- eMAG Bulgaria and Hungary: orders from emag.bg and emag.hu are synced too (choose the countries in the app Configuration, `emag_countries`). Their prices are recorded in RON at the BNR exchange rate, with the original EUR/HUF amount in the order note, and notifications say which country an order is from. Shipping labels for BG/HU orders are created through that country's eMAG, in its currency, with the courier account and pickup address you pick per country in Settings > Shipping labels.

## 1.7.1 (2026-12-03)

- Fixed missing text on PDF labels: the app now includes fonts, so labels whose PDF does not embed its fonts (like the test PDF) print their text, not just the lines and barcodes.

## 1.7.0 (2026-12-03)

- eMAG shipping labels: a label button on eMAG orders creates the AWB on eMAG (after you confirm courier, parcels, weight and the cash-on-delivery amount) and prints it on the USB label printer; Reprint prints it again without creating a new one. Set your courier account, pickup address and sender details in Settings > Shipping labels.
- Settings > Label printer can now print a test PDF, to check eMAG-style labels print the right way round.

## 1.6.0 (2026-12-03)

- Label printer: plug the USB label printer into the Home Assistant box and use Settings > Label printer in Atelier to check it is connected and print a test label. Printing eMAG shipping labels comes next.

## 1.5.0 (2026-12-03)

- eMAG sync: new eMAG orders are added to Atelier automatically (with inventory decrement), their status follows eMAG, and Home Assistant notifies you about new orders, cancellations, shipping updates, return requests, refunds and low inventory. Set it up in the app's Configuration tab (see the Documentation tab), and link eMAG products to Atelier products in Settings > eMAG sync or in the product editor.
- Saves are now safe across several open tabs: changes made elsewhere are merged instead of overwritten, and the app refreshes itself when the data changes.

## 1.4.2 (2026-12-02)

- Fixed the Orders search box losing focus after every typed character - you can now type a whole search without re-clicking the field.

## 1.4.1 (2026-11-12)

- Layout fixes for multi-item orders: each item now shows on its own line in the Orders table (long combined names were pushing the edit/delete buttons off-screen), and in the order dialog the product dropdown gets a full-width line so long product names are readable.

## 1.4.0 (2026-11-09)

- Orders can now contain multiple items: one order holds several products, each with its own quantity and sell price (per-item suggested prices, inventory still decrements per item, dashboard revenue split per product). Also fixed same-day ordering in the Orders list - orders now remember when they were created, so the newest-added appears first within the same date.

## 1.3.0 (2026-08-17)

- Trendyol shipping now follows the Under-Threshold Support Model: a reduced price-band fee (3/4/5/8) applies automatically when the Trendyol selling price is under the threshold (125 RON) and the parcel is under the max weight (10 kg); otherwise the standard weight-based FAN rate applies. Threshold, max weight, and both fee tables are editable in Settings.

## 1.2.0 (2026-08-17)

- Trendyol shipping is now weight-based (FAN Courier, Romania) using each parcel weight, replacing the old sale-price bands. Parcels under 1 kg = 10.55 RON; the Settings shipping-bands editor is now in kg.

## 1.1.1 (2026-06-02)

- Product/pack code is now editable when editing. Renaming a code checks for collisions and automatically remaps any pack components that referenced the old code.

## 1.1.0 (2026-06-02)

- Adopted semantic versioning: features bump the minor version, fixes bump the patch. This 1.1.0 rolls up the recent feature work (pack builder, inventory materials with automatic stock decrement, Trendyol shipping bands) and the product-breakdown cleanup. The 1.0.x history below is kept as-is.

## 1.0.14 (2026-06-02)

- Product expanded breakdown now shows the product-level price (costs + desired profit + PFA tax) without the channel-specific platform cut and Genius/shipping — those appear per channel in the Price-by-channel table below.

## 1.0.13 (2026-06-02)

- Fixed the Save settings button spacing in Settings (it was cramped against the status checkboxes).

## 1.0.12 (2026-06-02)

- Trendyol prices now include the platform shipping fee (Taxă de expediere) by sale-price band, mirroring how Emag Genius works. Genius still applies only to Emag. Added a Trendyol shipping bands editor in Settings; the Price-by-channel column shows Genius for Emag and shipping for Trendyol.

## 1.0.11 (2026-06-02)

- The app file no longer embeds any data — all products, platforms, inventory, orders and expenses live only in atelier-data.json. A fresh app starts empty; Reset now clears everything.

## 1.0.10 (2026-06-02)

- New expense no longer defaults its category to Materials — pick from the dropdown.

## 1.0.9 (2026-06-02)

- Desired profit and Genius tax labels are single-line so their inputs align with Packaging cost / their row.

## 1.0.8 (2026-06-02)

- Product editor layout: Additional cost aligns with Material cost, the inventory-materials list sits under them, and the Emag & Trendyol tiers share a row.

## 1.0.7 (2026-06-02)

- Inventory items now have a unit price. Products can list inventory materials used (with quantities) whose cost is added to the price alongside the manual Additional cost. Placing a new order automatically decreases the stock of those inventory items. Packs inherit their components materials.

## 1.0.6 (2026-06-02)

- Fixed modal layout overflow — long product names (e.g. packs) no longer push the right-hand fields outside the dialog.

## 1.0.5 (2026-06-02)

- Pack builder: packaging cost is now editable (auto-fills to the largest component box, override it for a bigger box).

## 1.0.4 (2026-06-02)

- Pack builder now has an editable Additional materials field (e.g. "3x tea light").

## 1.0.3 (2026-06-02)

- New pack builder — create a product from existing products + quantities. It sums material weight, build time and additional cost; keeps the highest material rate, packaging (one box) and Emag/Trendyol tiers; and prices it automatically. Packs cannot be used as components of another pack.

## 1.0.2 (2026-06-02)

- Expense category dropdown now lists the categories already used in your expenses (plus common defaults), instead of a fixed set.

## 1.0.1 (2026-06-02)

- Lighter build — sample orders/expenses are no longer bundled inside the app file (your data loads from atelier-data.json), dropping the file from ~160 KB to ~60 KB. “Reset to seeded data” now clears to an empty ledger.

## 1.0.0 (2026-06-02)

- First versioned release — dashboard with yearly archives, orders (inline status, product-scoped channels), per-product pricing (RON/kg material, PFA & Emag Genius, price-by-channel), inventory, expenses, platforms with PFA flag, daily auto-backups (rolling 7), file auto-save with one-click reconnect, and a collapsible, alphabetical product list.
