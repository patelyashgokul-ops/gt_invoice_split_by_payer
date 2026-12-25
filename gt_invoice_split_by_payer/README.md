# Invoice Split by Payer · operator guide

Allocate a shared charge to the customers responsible for paying it. A payer is the billing partner who will owe the balance on a separate customer invoice. The original and the generated invoices stay in the same company.

## Installation and access

Use Odoo 20 Community with Invoicing (`account`) and a configured chart of accounts. Put the `gt_invoice_split_by_payer` directory on the server's addons path, restart Odoo and update the Apps list in developer mode. Clear the Apps filter, search for **Invoice Split by Payer** and select **Activate**.

In Settings, open each authorized user and grant billing rights and the **Invoice Split User** group. The **Invoice Split Manager** group includes the user role and adds reversal. Native invoice and company permissions still apply. Verify the selected companies, active customer addresses, receivable accounts and payment terms. Use separate splits for separate companies.

## Prepare the original

In Invoicing, open **Customers → Invoices → New**. Use a standalone customer invoice in draft, in the selected company's currency, before any posting or delivery. Set the customer, dates, active sales journal and positive income charges. Use up to 100 financial charges and 2–50 distinct commercial payers. Save the draft before splitting. Use positive quantities and unit prices, standard discounts below 100%, and valid analytic distributions. The module checks the effective tax and income mappings for each billing partner.

Use no tax or simple nonnegative, price-excluded sales percentages due on the invoice. Multiple rates must be independent and retain their account and reporting treatment. Enter gross amounts in exact currency increments and percentages to at most four decimal places. Each new invoice rounds independently. Odoo must be able to reproduce every target without an adjustment line.

## Allocate and check

1. Choose **Split by Payer**. Add each billing recipient once. A contact and its parent count as one commercial identity.
2. Choose **Percentage** for shares totaling 100% or **Fixed amount** for amounts including tax totaling the invoice gross. Leave at most one row blank and tick **Remainder** to assign the balance.
3. Choose **Calculate Preview**. Compare original, proposed and difference rows, including taxes. On a 330.00 invoice with 300.00 net and 30.00 tax, 33.33%, 33.33% and the remainder yield 109.99, 109.99 and 110.02.
4. Confirm billing responsibility and choose **Validate Split**. Validation alone creates no invoices. Choose **Generate Invoices** once and confirm. The original is cancelled and retained. Bill only the new payer invoices.
5. Review the drafts internally. Post each approved invoice before printing, sharing, emailing or taking payment. Choose **Confirm** to post. Check the assigned number and due dates. Choose **Pay**, select a journal, enter the receipt amount and date, confirm and reconcile the bank transaction where required. A partial payment leaves the other invoices unchanged.

## Review or correct

Open **Invoicing → Customers → Invoice Splits** or use **Split History** on the original. A generated split is active. A reversed split is retained history. The reconciliation table records amounts at validation or generation. The Generated Invoices tab shows current status and posted balances. Use the distribution tab for charge-level net allocations. Tax is reconciled at invoice and tax bucket level.

Before posting, Odoo can display an invoice as **Draft Invoice** or **Unnamed**. Use the split reference (for example, `SPL/000003`), original customer and payer amounts to identify the batch. Open **Generated Invoices** and check the billing partner before confirming a draft. Odoo assigns the invoice number when you post it.

For an error before any payer invoice was posted, paid, credited or issued, open the generated split and choose **Reverse Split** as a manager. Review the whole batch and enter the business reason. Confirm cancellation of every child and confirm no known external sharing, including manual copies. Choose **Confirm Reversal**. All children remain permanently cancelled. Edit, post or split the restored original using a new preview. Never reuse a cancelled child.

Any posted or issued invoice may already be in accounting or a customer's hands. Use the appropriate standard accounting correction, including a credit note where applicable. This does not restore the original. Unknown historical delivery status also prevents reversal.

## Maintenance and limits

Back up the database and filestore together and verify restoration before an upgrade. Test the module update in staging with representative drafts, settled invoices and history. Confirm company access, open balances and protected links before returning to service. Allow enough request time for the largest batches. Preview, generation and reversal can each take substantial time.

Before using large splits, test the largest expected invoice in staging through the same web proxy and worker configuration used in production. Measure generation and reversal separately. Ask your administrator to check the proxy and Odoo request timeouts against those measurements. The limit of 50 payers and 100 charges permits up to 5,000 allocation records.

If the browser times out, wait for the request to finish, reload the original and check **Split History**. If a generated split exists, open its invoices. If the original is still a draft and no generated split exists, confirm with the administrator that the previous transaction has ended before recalculating. Never issue a replacement invoice while the outcome is uncertain.

Uninstall removes the module's audit data and controls. It is blocked while any split exists, including validated and reversed records. Keep the module installed on databases with history. On an unused database check the register across all companies and make a verified backup before an administrator uninstalls from Apps.

Do not use vendor bills, credit notes, previously posted documents, foreign currency, linked sales, stock, POS, subscriptions, down payments, negative charges, fixed, included, compound or withholding taxes, cash rounding, early payment discounts or unsupported localization and EDI flows. There is no automatic posting, mailing, claim handling or redistribution of payments. Review external integrations separately.

## Troubleshooting

| Symptom | What to do |
| --- | --- |
| Split by Payer missing | Save a standalone customer draft. Check its state, selected company, billing rights and split group. |
| Percentages do not add up | Enter exactly 100% or leave a positive share for a single automatic remainder. |
| Fixed amounts do not add up | Include tax and use the company currency increment. Use the remainder for the unpaid balance. |
| Original cannot post | Check Split History. Bill the payer invoices while the original is consumed. |
| Financial fields protected | Correct an eligible draft batch through manager reversal, then prepare a new allocation. |
| Invalid total or duplicate payer | Check positive values and currency increments, distinct commercial entities and one optional remainder. |
| Fiscal mismatch | Check billing and delivery addresses. All fiscal mappings must preserve the approved tax and income treatment. |
| Missing configuration | Verify active journal, income and receivable accounts, company permissions, payment terms and valid analytic distributions. |
| Unsupported tax or rounding mismatch | Use simple price-excluded sales percentages or no tax. Adjust shares or gross amounts and recalculate until every difference is zero. Never add an artificial tax adjustment. |
| Stale preview or already generated | The invoice or accounting setup may have changed. Refresh the original, check history, recalculate and revalidate. Start a new preview only if it is still a billable draft. |
| Reversal blocked | Review posting, payments, credits, delivery, company access, lock dates and configuration changes. Do not remove evidence to force a reversal. |
| Unauthorized or concurrent change | Verify both roles and access to the complete batch. Reload after the other transaction finishes and inspect the state before retrying. |

## Frequently asked questions

**Can several customers share an invoice?**

Yes. Allocate an eligible standalone customer draft to distinct billing partners. Each receives a separate draft for review.

**Can I set a fixed amount?**

Yes. Enter the gross amount including supported taxes.

**Can one payer take the balance?**

Yes. Select Remainder for one payer and leave that share empty.

**What happens to the original?**

Generation cancels and protects it. The original and its allocation history remain available.

**Are invoices posted automatically?**

No. An accountant reviews and posts each draft before delivery or payment.

**Does every tax setup work?**

No. Unsupported tax treatment or any unresolved rounding difference blocks generation.

**Can I reverse a split?**

A manager can reverse an eligible complete batch with known history before posting, settlement or issuance.

**What if a payer invoice was posted?**

Use standard accounting corrections where appropriate. A posted child blocks reversal of the batch.

**Can payment terms differ?**

Yes. Supported payer terms can differ when the accounting treatment remains compatible.

**Can I use multiple companies?**

Yes. Each split stays in one company and requires access to that company.

**Can I split a foreign-currency invoice?**

No. Use the company currency.

**Can I split a vendor bill?**

No. Only eligible draft customer invoices qualify.

## Golok Technology

[Schedule a Demo](mailto:patelyash.gokul@gmail.com?subject=Schedule%20Demo%20-%20Invoice%20Split%20by%20Payer&body=Hello%20Golok%20Technology%2C%0A%0AI%20would%20like%20to%20schedule%20a%20demonstration%20of%20your%20Invoice%20Split%20by%20Payer%20application.%20Please%20share%20the%20available%20demo%20options.%0A%0AThank%20you.) or contact [patelyash.gokul@gmail.com](mailto:patelyash.gokul@gmail.com). Include the steps and a redacted screenshot when requesting help.
