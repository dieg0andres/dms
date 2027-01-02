# DMS

The Demand Management System uses Python 3.12, Django 5.2 and a separate
SQLite database per environment.

## Directories

The dashboard at `/` links to cases, certified mail, case closure reasons, medical service
providers, insurance companies, lawyers, document templates and Django admin
at `/admin/`.
The provider, insurance company and lawyer directories
allow anyone who can reach them to add, edit and delete entries
without signing in. Use test data while access is open.

Each directory button on the dashboard shows its active entry count, including
zero. Each provider office counts separately. All three directories open
on **Active**. Use **Inactive** to find former
business relationships or **All** to search both groups. Open a record and
choose **Deactivate** to review and confirm. For providers and insurance
companies, anyone with case viewing access sees the active and closed case
counts before confirming. **Reactivate** restores the same entry, including
its contacts. Delete remains a separate action. Django admin shows and
filters status. Change it from the directory so confirmation is always used.

Migration 0021 adds an active flag to providers, insurance companies and
lawyers. Existing and new entries start active. Each provider office has
its own status. Lawyers remain independent of cases.

In Cases, Medical service providers and Insurance companies, select a
column heading to sort and select it again to reverse the order. Use the
funnel beside the heading to filter.
Choose a provider or insurer from the list for an exact match, or type part
of a name. Duplicate names include an address and record number. Date and
amount ranges include both endpoints. Search, filters and sorting carry
across pages. The forms use POST to keep search terms out of the URL.

In the directories, **Contacts** and **Personal contacts** sort by count.
Filter for records with or without contacts, or search the contacts by
name, phone, email or position. **Official contact** sorts by name and
accepts a name or phone number. **Tax ID** sorts and filters using only
the digits visible to the current visitor.

### Cases

At `/cases`, select a patient’s name to review and edit the case. The status
appears below the patient’s name. Cases start in newest-first order.
**Tracking** shows a check mark when a certified mail number is assigned
and an X otherwise. **PSD generated** shows the date of the latest saved
pre-suit demand letter. **PSD sent** shows the recorded sent date. Missing
dates stay blank. To find letters awaiting mailing, filter **PSD generated**
to **Yes** and **PSD sent** to **No**. Verify the letter’s tracking number
on the case before mailing.

Case editors can check active cases. The header checkbox selects all active
rows on the current page. Changing page, sort order or filters clears the
selection. Choose **Recommendations** to mark, replace or remove recommendations.
Review the proposed changes and any exclusions before confirming. The original
recommendation date stays intact when a case is already at the requested stage.

Printing and marking sent require an unsent mailing, an assigned tracking
number and a saved letter. Every case in a shared envelope must qualify.
DMS shows mailing eligibility warnings only when you choose **Print PSDs**
or **Mark PSD as sent**. Your selection stays checked so you can adjust it.

Choose **Print PSDs** to open one Chrome print preview with the latest
saved letter for each checked case. Letters follow the list order, keeping
cases in the same envelope together. If an envelope includes unchecked cases,
DMS asks before printing just the selected letters. If a selected letter has
missing or outdated tracking, or its PDF cannot be prepared, the whole batch
stops. Correct the problem or uncheck that case and try again.

Check **single-sided** printing in Chrome so different cases stay on separate
sheets. Printing or canceling leaves the same cases checked and sent dates
unchanged. The combined PDF is temporary. Use **Print** on a case for a
specific saved version or to reprint a sent letter.

After mailing, choose **Mark PSD as sent** to record today’s sent date.
With the same selection and sort, envelopes and checked cases appear in
the same order as the print preview. Any unchecked cases appear last in
their envelope. Confirm those additional cases if prompted,
then choose **Save PSD sent date**. DMS records today’s Eastern date for the
whole group together. This only records mailing. It does not send or
generate letters. Use the individual case editor for a different date.

The case detail page shows a name that combines the provider’s current short name,
the patient’s last name and the date of loss, as in
**Harbor West - García-López - 01NOV26**. Corrections update the displayed name
automatically. Two cases can have the same name. Use the permanent number
underneath to tell them apart. Saved letter filenames and storage paths stay unchanged.

Search Cases or Certified mail by case name, number or loss date such as
`01NOV26`. In Cases, you can also search by patient, claim or policy number,
either provider name or the insurer's short name. Next to **Case status**, open **All providers**
to select one or more offices by short name, or enter part of a provider
name. Choose **Apply**. Selecting one office hides the Provider column and
shows its name above the table. Choose **Clear** in that menu to restore
all providers without changing other filters.
Use the local loopback preview or sign in as staff with the appropriate
case permissions. Django admin protects cases linked to certified mail from deletion.

Each case links to one provider office and one insurance company. The case
shows the current short names of both.
A linked provider or insurer cannot be deleted. **Same as patient**
keeps the policyholder name in sync. On a new case, service must start on
or after the date of loss. Service must end on or after the start date.
All three dates can be the same. Enter prior payments in **Amount paid**.
The original balance at creation is the smaller of the provider charge
and $10,000, less prior payments, with a minimum of $0. Later changes to
these inputs adjust the remaining balance and leave the original intact.
Use **Log correspondence** to credit new payments.

**Add case** and **Save and add another** both fill in the provider office,
insurance company, claim / policy number and date of loss from the most
recently created case. You can change all four. If a provider or insurer is
no longer available, its dropdown starts blank. When both are available,
the cursor starts in **Patient first name**. Editing an older case does
not change the defaults.

Choose **Save case** to open the saved case. For a batch, choose
**Save and add another** to see the saved case number and start a fresh
form. Patient details, service dates, amounts, comments and files stay
with the saved case.

If you can view cases, either save button warns you when an active or
closed case has the same patient name, provider office and date of loss.
The comparison includes the middle name when entered and ignores differences
in capitalization and extra spaces. Select a linked case name for a read-only
summary. Close the summary to return to the warning. Cancel returns to Cases
without saving. Continue saves a separate case using your original save choice.
Press Escape in the warning to return to your draft.

New cases and replacement assignments offer active providers and insurers.
Existing cases keep their current selections, marked **Inactive** when
applicable. Deactivating a directory entry leaves case status, letters,
attachments and certified mail unchanged.

The **Provider status** and **Insurer status** filters use the current
directory status and both default to **All**. This keeps every active case
visible on first opening Cases, matching the dashboard count. Choose
**Active** in both filters to see only cases with two active parties.
Combine either filter with case status, specific providers, an insurer
or a search.

The optional **Comments** field stores multiline text on the case.
Comments are visible on the case detail page and stay out of demand letters.

Migration 0005 adds the Case table. SQLite generates a unique case number
such as `DMS-000001` from the internal ID. Case details show the date of
the latest saved pre-suit demand letter.

### Case stages and worklists

**Cases** and dashboard worklists show up to 100 cases per page.
**Remaining balance** shows the amount still outstanding after benefits.
On the dashboard, each active case appears in exactly one worklist. Open
any count to see the oldest cases in that stage first. **Cases** still
opens newest first. Reversing the **Stage** sort reverses the groups and
keeps the oldest cases first within each group. Use the Stage filter to
select multiple stages together. Closed cases show a dash and keep their
prior stage in history.

| Stage | When a case appears | Worklist order |
| --- | --- | --- |
| Pre-PSD | No PSD sent date | Date created |
| Awaiting response | Sent, no response, fewer than 35 calendar days | PSD sent date |
| Follow-up due | No response after 35 calendar days, starting on day 35 | PSD sent date |
| Response received | An insurer entry is marked as a PSD response | First qualifying date received |
| Potential suit | Recommended any time after sending a PSD | Recommendation date |
| Potential closure | Recommended at any time, including before sending | Recommendation date |
| Resend PSD | Recommended after sending, before a response | Recommendation date |

The clock uses Eastern calendar dates and starts on day zero. Marking an
insurer entry as **Response to PSD** stops it. Expand an insurer entry to correct
that designation. Each correction and recommendation change is recorded in
**Case history**. Payments alone never close a case or clear a recommendation.
A recommendation takes priority until changed, removed or acted upon. Removing
it restores the underlying stage. Reopening uses the original dates and
responses without restoring a recommendation. Lawyer assignment and litigation
are planned for a later phase.

### Resending a PSD

1. Choose **Resend PSD** on the case or **Mark for PSD resend** in the list.
   Other cases in the original envelope keep their mailing and clock.
2. Under **Pre-suit demand**, choose **Assign replacement number**. Use a
   new label or join a pending envelope for the same insurer. Choose
   **Generate replacement PSD**. The earlier sent date remains in effect.
3. Print and mark the new mailing sent as usual. Only saving the replacement
   sent date clears the recommendation and restarts the 35 days. **Mailing
   history** keeps each sent date, tracking number and available letter link.
4. If a PSD response arrives first, DMS blocks the resend. The mailing warning
   identifies the patient and case number even when you select another case
   in the same envelope. Review the reply and change or remove the
   recommendation. Remove any printed replacement
   from its envelope. Canceled copies are kept as **Not sent**. Other cases
   in the pending envelope keep their label and letters.

If a letter or envelope changes in another tab, reload the case or repeat
the review before confirming. The **Print** button rechecks the resend
before opening the PDF. Saved copies remain available for download.
If DMS cannot identify one uncanceled letter for a mailing, **Mailing
history** shows **Letter version unconfirmed** in place of the link.

When you correct a sent date, **Case history** shows the previous and corrected
dates and the tracking number when available. For a shared envelope, every
affected case records the same correction. Later resends keep their own dates.
Earlier corrections that recorded only the new date still show that date.

Migration 0026 adds recommendations and extends case history. Migration 0027
records existing mailings from known sent dates and tracking information.
It links a historical letter only when a single matching copy can be identified.
Both migrations leave the stored documents in place.

### Certified mail

1. Open **Certified mail** at `/certified-mail` and choose **Add tracking numbers**.
   Enter one USPS Form 3800 label per line, in stack order. DMS accepts 22 digits
   with or without spaces and preserves leading zeros. Valid entries are added
   immediately. Skipped lines show errors and duplicates, including repeats
   within the batch. The directory shows **Available**, **Assigned**,
   **Sent**, **Lost**, **Pending review** and **Unavailable** labels.
   Expand a case count to see linked cases, including previous mailings.
2. On an active case with no sent date, select **Assign tracking number**
   under **Pre-suit demand**. DMS takes the first available label in entry
   order. If the same insurer has a pending envelope with only active cases,
   confirm that the envelope is still open and going to the same address.
   Select an existing envelope, use a new number or cancel.
3. Generate the demand letter after assigning its number. Changing the
   assignment leaves saved files unchanged. Check the warning beside an
   older letter and generate a fresh copy before mailing.
4. Once every case in the envelope has a saved demand letter, use
   **Enter sent date** on the case page to enter the date manually or
   **Mark PSD as sent** in Cases to record today's date (Eastern time).
   For a shared envelope, confirm the cases before saving the date.
   Corrections apply to the whole envelope and require all its cases to be
   active. A sent label cannot be unassigned or used again. DMS does not
   contact USPS.

Save a case before assigning a number. The insurer is fixed while a number is linked.
**Unassign** removes the case from an unsent envelope. If it is the last case,
confirm the label is usable before returning it to its original place in the queue.
Closing a case removes it from a shared unsent envelope. When the last case
leaves a pending envelope, choose **Yes** to return a reusable label, **No**
to make it unavailable, or **Decide later** to hold it for review. Bulk
cancellations show all affected labels in the same confirmation. In Certified
mail, open **Pending review** to return a label or mark it unavailable.
If an unavailable label is still unused and usable, open **Unavailable**,
choose **Restore**, verify the number and select **Restore label**. The
label returns to its original place in the queue. **Cancel** leaves it unavailable.
Sent envelopes retain their links when cases close.

If an unused label goes missing, choose **Mark as lost** in Certified mail
and confirm the number. The **Lost** tab shows the date in Eastern time.
Lost labels stay in inventory for duplicate detection and are excluded
from assignment and availability counts. Choose **Restore** if the label
turns up. This clears the lost date and restores its original queue position.

For an assigned, unsent label, first unassign it from every linked case,
then immediately mark it as lost. Sent labels cannot be marked lost.

Case viewers can read the inventory. Case editors can add, assign, mark
lost and restore labels.
The Django admin inventory is read-only. Migration 0019 preserves previous
manual entries, links valid numbers without guessing an assignment date and
leaves other entries as historical text. Conflicting insurers or sent dates
for the same label stop migration for review. New letters record the number
printed at generation. Earlier files and templates stay unchanged.

#### Scan certified mail labels from an iPhone

**Certified mail → Scan labels** opens `/certified-mail/scan`. Use blank Form 3800
labels only. Take a photo or select up to 10 photos, each up to 16 MiB and
50 megapixels. Keep up to 10 number strips visible per photo. Check the photo
order before scanning. DMS processes the queue one photo at a time, reading
from top to bottom, then left to right within a row. Retry or remove a failed
photo without rescanning completed ones.

Compare the results with the photos. Correct, confirm or skip questionable
numbers. **Add** saves the ready numbers in displayed order and rechecks the
inventory for duplicates. Scans check the 22 digits and Mod 10 check digit.
This catches some errors, so also compare the counts and digits before
saving. Manual entry keeps its existing rules.

The server converts HEIC, JPEG, PNG and WebP images to JPEG without EXIF
before sending them to OpenAI's Responses API with `store=false`. API usage
is billable. DMS keeps photos and review state only for the current operation.
Refreshing discards the review. Only confirmed numbers go into inventory.
The main DMS route requires case editing access or the usual local preview.

**Private development preview**

Run from the main Mac checkout for persistent development inventory or a
task worktree for a separate test inventory. Use the same checkout for the
key, desktop and phone. Keep Tailscale connected.

1. Create a [project key](https://platform.openai.com/api-keys) with permission
   to create Responses. Check API credits and model access. Run
   `./tools/scanner-key` in a terminal and paste the secret at the hidden
   prompt. It writes a private, Git-ignored `.env.scanner` in this checkout.
   Use the same command to rotate it, then refresh the page. The server can
   alternatively read `DMS_OPENAI_API_KEY` from its environment. Never put
   the key in a URL, a browser, a commit or a message.
2. Use `./tools/dev` on main or `./tools/dev 8047` in a task on a free port.
   In a second terminal run `./tools/phone-preview`. It starts a
   scanner-only loopback listener on port 8048 with debug pages disabled and
   a temporary private Tailscale Serve HTTPS route on port 8443. Only the
   Mac owner's Tailscale login can use this route. Keep both the Mac and
   preview running. Ctrl+C stops the phone listener and its Serve route.
3. In iPhone Chrome with the same Tailscale account, open the printed link.
   Use **Share → Add to Home Screen** for direct access. An online connection
   is required. Check that scanning a stack with an overlapping single-label
   photo offers each unique label once. Check inventory and assignment order
   on the Mac. Reopen the scanner after switching checkouts. New labels
   saved from the main preview go into the persistent development database.
4. The default model is `gpt-6.1-terra`. For a later comparison set
   `DMS_SCANNER_MODEL` in the checkout's private `.env`, restart the previews and
   compare the same photos at the review step without saving. Count missed,
   incorrect and flagged numbers separately.

### Closing and reopening cases

New cases start **Active**. The **Case status** dropdown defaults to **Active**.
Choose **All** or **Closed** to change the view. The selection carries through searches,
column filters, sorting and pagination. Case creation and status dates on
these screens use Eastern time.

Case editors can select **Close Case** at the bottom of the edit page.
Select a shared reason, add a new shared reason, or choose **Other** and
enter a one-time explanation. Comments are optional. The dialog shows the
balance after pending edits. A balance above zero is allowed. Confirming
saves the edits, selected files and closure together. DMS records the
current time automatically. Canceling returns to the unsaved form.

Closed cases are read-only, including in Django admin. Attached documents
and saved demand letters remain available for download and saved letters
can still be printed. Reopen before changing a case, managing uploads,
generating or deleting a letter, or deleting the case. On the case page,
**Reopen Case** allows an optional comment. **No** leaves the case closed.
**Yes** returns it to Active and opens the edit form.

**Case history** shows creation, closures and reopenings, newest first.
It records the timestamp, username when signed in, and any status comment.
Each closure preserves its original reason wording and balance. The history
stays with the case through future edits and reopenings. Deleting an active
case in admin also deletes its history.

Use **Case closure reasons** at `/case-closure-reasons` to manage the shared
list. Case viewers can read it and case editors can add, rename and remove
reasons. Removing an unused reason deletes it. Removing a used reason
retires it from future selections until restored. **Other** is always
available and never adds its explanation to the shared list.

Migration 0018 marks every existing case Active, records one Created entry
at its original creation time and installs six editable starting reasons.
It leaves existing case documents and letters in place.

### Pre-suit demand master template

On the dashboard open **Document templates** at `/document-templates/`.
Everyone in the local preview can manage the master and generate letters
without signing in. Template actions have no account or role requirements.
Existing case access checks still apply outside local development.

1. Download the active master, edit a copy in Word and save as `.docx`.
   For an empty installation, start with a master from the business.
2. Upload a draft up to 10 MB. DMS checks the Word package and all 15
   required bracketed fields listed on the page. Fields can repeat, span
   formatting runs and contain extra spaces. DMS leaves the old
   `[DEPARTMENT, if available]` placeholder blank in letters made from
   earlier templates. Use trusted files. This check
   does not scan for malware or verify the letter's legal language.
3. Download the sample Word letter with fictional data. Activate the draft
   when ready. Restore a previous version from history to use it again.
4. In **Cases**, open the case, assign a certified mail tracking number
   and use **Generate demand letter**.
   DMS inserts all official insurer names in entry order, one per line.
   `[INSURANCE COMPANY CONTACT NAME]` uses the insurer's official contact.
   Personal contacts never appear on the letter.
   Each new letter includes the assigned tracking number.
   Dates on letters use Eastern time. Under **Saved letters**, choose
   **Download Word**, **Download PDF** or **Print** for the copy you want.
   Generating a letter never changes the sent date or sends mail.

Saved letters and Word downloads share a name such as
`PSD - Harbor West - García-López - 01NOV26.docx`. It uses the provider's
short name, the patient's last name and the date of loss. DMS strips
periods, number signs and unsafe filename characters from names while
keeping accents, apostrophes and hyphens. It keeps the original text inside
the letter. Each generation saves a separate copy, even if the names match.
Migration 0015 labels older letters using the linked case at migration time.
Subsequent case and provider edits leave saved filenames unchanged.

**Generate demand letter** saves Word first. A background job converts
that exact file to PDF and saves it beside the Word file. You can use the
case or download Word immediately. You can also leave the page. Each
conversion uses a private temporary directory and LibreOffice profile.

**Download PDF** and **Print** read the same verified PDF. If you click
while conversion is running, DMS waits for that job. Once saved, the PDF
stays unchanged across edits to the case, master, installed fonts or
LibreOffice version. The download uses the Word filename ending in `.pdf`.

**Print** opens desktop Chrome’s print preview for the selected saved
letter. Both PDF actions require case view access.
Choose a printer and confirm in Chrome, or cancel to return to the
case. Either way the case dates stay unchanged. Keep Chrome’s built-in
PDF viewer enabled. If the viewer is disabled, use **Download PDF**.
The printer only needs to be available to the computer running Chrome.

Each DMS server creating new PDFs needs LibreOffice Writer and the fonts
used by the master. The application deployment does not install them. DMS looks
for `soffice` or `libreoffice` on the service PATH, then in the standard
macOS application location. Set `DMS_SOFFICE` to an absolute executable
path if needed. Verify a sample against Word after setting up the converter
or changing the master, since substitute fonts can affect page breaks.
If conversion is unavailable, Word and existing PDFs remain accessible.

Migration 0016 adds the PDF path, size and checksum to each letter record.
The migration leaves existing files alone. Each web process uses one
background thread for queued conversions after the Word save commits.
The queue is in memory. For older letters, interrupted jobs or failed
conversions, the next PDF download or print request creates and saves the
missing PDF from the verified Word file. A lock on the Word file keeps
concurrent requests from converting the same letter twice. The backup
helper checks both files when a PDF has been saved.

Canceled replacement letters and letters linked to prior mailings remain in history.
For other letters on active cases, editors can use **Delete** and confirm the
filename, generation time and template version. DMS permanently removes
the saved Word file, its PDF and the letter's database record. Deleting
during conversion prevents the pending PDF from being saved.
Other letters, the master, case uploads and copies already downloaded
stay intact. The generated date follows the latest remaining letter in
Eastern time and clears when the last one is deleted. The sent date and
tracking number remain unchanged.

Migration 0008 adds `DemandTemplate` and `DemandLetter`. SQLite stores
versions, paths, file sizes, checksums, timestamps and case references.
Master versions are global files in `case-documents/document-templates/pre-suit-demand/`.
Each generated letter has its own files in `case-documents/<case number>/letters/`
and records its source version. A saved letter prevents deletion of its case
and source master. Django admin has read-only indexes for both models.
These are private runtime files. A code checkout or migration alone does
not install the master. Preserve the database and files together when
moving the local preview.

### Incoming correspondence

On an active case, select **+ Log correspondence** beside **Edit case**
or in the **Correspondence** section. You can log mail or email before
or after sending a PSD. **Date received** is automatic on save in Eastern
time. **Correspondence date** starts at today's date when the dialog opens.
Change it to the date the sender wrote the letter or email.

1. DMS starts with the case insurer and **Mail**. Change **From** to
   the case provider or **Other** if needed. For **Other**, enter the
   sender's name. Select **Email** for an email.
2. For insurer correspondence, answer whether a payment was included.
   **Yes** opens payment details. Providers and other senders bypass this question.
3. If the PSD has a sent date, check **Response to PSD** for an insurer
   reply, including a denial without payment. The first qualifying receipt
   ends the current wait even when it refers to an earlier mailing.
4. Add any notes and a brief document description. Choose or drop files
   together or in batches. Use **Remove** to exclude a file before saving.
   Select **Save correspondence**.

Entries appear newest first. Expand one to read the details, add more
attachments or delete an attachment. The **Correspondence from** link in **Documents**
opens the same entry. Both sections offer **Download** and **Print** for
the same file. Confirming deletion removes the file from both sections
and keeps the entry. The five standard document slots remain separate.
Closed cases keep read-only access.

Migration 0024 adds correspondence and links repeatable uploads to each
entry through the existing case document table. The same file types,
10 MB per-file limit, storage, permissions and backups apply. Sender names
stay as recorded when directory names change. The admin index is read-only.

### Payments

For one or several checks, enter the combined **Benefits**, **Interest**,
**Penalty** and **Postage** for the case. Unused amounts count as zero.
The method defaults to **Check**. Both method and reference are optional.
Use one line per check number and include any notes on that line.

Choose **+ Apply payment to another case** to split the receipt. Search
active cases by number, patient, provider or claim, across all insurers.
Enter each case's portion and the total payment independently. Each case
must receive a positive amount and the remaining amount to allocate must
be $0.00. The sender, correspondence, references and attachments are shared.
The PSD response checkbox applies only to selected cases with a sent date.

Only benefits reduce the remaining balance. DMS warns about excess benefits
and reports the overpayment separately. Cases remain open until closed
manually. The Cases list, balance filters, new demand letters and closure
use the remaining balance. New letters combine prior payments and subsequent
benefits in Amount Paid. Saved letters and past closure balances stay intact.

Expand an entry to review the distribution, **Correct payment** or **Void
payment**. A correction replaces the whole distribution and keeps previous
versions in **Payment history**. Keep the originating case in the split.
Each case that stays in the split keeps its own **Response to PSD** setting.
New or re-added cases start as general correspondence. Mark a response
on the individual case if needed.
To reverse a payment, enter a reason. Voiding removes all credits and keeps
the correspondence, attachments and history. A closed case makes shared
payments and files read-only until it is reopened.

Migration 0025 snapshots each existing case's pre-payment balance from its
current inputs. Historical correspondence dates remain unknown. Earlier
payment flags receive no automatic credit. Use **Record amounts** to fill
them in. Payment revisions and allocations have read-only admin indexes.

### Case documents

Use **Documents** when adding or editing a case. The five optional slots
are Assignment of benefits, CMS 1500, Ledger, Explanation of benefits and
Bundled documents. Use **Bundled documents** to upload an already combined file.
Each holds one file up to 10 MB. Supported formats are PDF, JPEG, PNG,
Word (`.doc` and `.docx`), single-file Pages (`.pages`) and plain text
(`.txt`). Save Pages packages as a single file before uploading. DMS checks
format markers and preserves the original bytes. It does not scan for
malware. Saving a replacement removes the previous copy.
There is no version history. Deleting a case also removes its documents.

On the case detail page, choose **Print** beside **Download** to open
desktop Chrome’s print preview for that upload. Confirm the printer or
cancel in Chrome, just as for a saved demand letter. Anyone who can view
the case can print its documents, including after closure. Reload the case
if a document has been replaced since you opened the page.

PDFs print directly. DMS fits a JPEG or PNG scan on one US Letter page.
Word, text and Pages files use the same local LibreOffice installation
as demand letters. Pages requires a build with the Apple Pages import
filter. Check the preview for formatting differences. If a file cannot
be previewed, choose **Download** and print it in its original application.
Printing leaves the upload, case dates and history unchanged. DMS keeps
no extra PDF for an upload.

From a case, choose **Manage documents** and then **Delete** beside
**Replace file**. Confirm the document type and filename. DMS immediately
removes the saved file and its database record. The slot returns to
**Choose file**. You can continue editing the case. Canceling the case
edit will not restore a deleted file. If you have selected a replacement
for that slot, use **Clear selection** to show **Delete** again.

Migration 0006 creates a document table. SQLite stores the case reference,
document type, original filename, size, content type, upload timestamp and
relative path. Files live under `case-documents/` beside the active SQLite
database. For example, a saved ledger might have a path like
`DMS-000001/ledger-<unique-id>.pdf`. Each download goes through case
permissions. Keep this private directory outside static serving. Do not
move or rename individual files. The documents index in admin also requires
the document view permission outside the local preview. Migration 0007
widens the content type field to fit the full Word document media type.
Migration 0023 adds Bundled documents to the allowed document types.

### Database and document backups

Run `./tools/backup` for the current local development checkout. This and
the release procedure use the same [snapshot helper](.agents/skills/deploy-dms/scripts/sqlite_snapshot.py).
It creates one private `prechange-*` directory beside the database with
`db.sqlite3` and a complete `case-documents/` tree. An empty tree is valid
before the first upload. Allow space for both. Run when nobody is editing
cases because the helper reserves the SQLite writer slot while copying.
It verifies the database, file copies and saved references before making
the backup directory available.

On local `master`, manual backups and successful migration backups share a
limit of **two**. Each success keeps the two newest verified pairs and
removes older successful pairs. An integration counts only after the final
checks pass. Failed or interrupted migrations keep their recovery copies
outside this limit, even after a successful retry.

The private, Git-ignored `.dms-backup-history/` folder records successful
pairs. Cleanup skips unrecorded backups and pairs that have changed or
fail verification. Task worktrees and production have separate backups.
This policy applies to synthetic development data. Review it before using
real records.

Keep both parts together when copying or restoring. A manual copy of just
`db.sqlite3` omits attachments. A local snapshot is on the same disk and
is ignored by Git. Preserve needed backups and uploads before retiring
a worktree. Before deployment review storage access, off-host backups and
the proxy request limit. Five 10 MiB files in one request need more than
50 MiB to allow for the form fields and multipart headers.

### Lawyers

At `/lawyers`, select **Add lawyer** and enter a firm and a name. Phone
number and email are optional. Search by any of the four fields. Select
a name to edit the record. To remove it, choose **Delete lawyer** on the
edit form and confirm. Lawyers are independent of cases.

### Medical service providers

At `/medical-service-providers`, enter both an **Official name** and a
**Short name**. Use **Copy official name** to fill in the short name once,
or type a different one. You can edit either independently. Lists and case
forms display the short name. Search finds either name. Demand letters use
the official name for `[MEDICAL SERVICE PROVIDER NAME]`. Migration 0020
copies each existing official name into the short name without changing
the original name, case links or saved letters.

Save a provider with no contacts or use
**Add contact** for each person at that office. Each contact needs a name.
Phone number, email and position are optional. Search by any of these fields
and expand the contact count in the directory to see the results. Edit a
contact on the provider form or choose **Remove** and save to delete it.
The editor shows 25 saved contacts per page. Save before switching pages.

Each `MedicalServiceProviderContact.provider_id` points to one provider
office. Offices with the same name or tax ID have separate contact lists.

The provider list and edit form show all nine tax ID digits, including
leading zeros, in the local preview and for signed-in staff with permission
to change providers. Other visitors see only the last four digits. Leaving
the tax ID blank when editing keeps the saved number.

Migration 0014 moves each populated set of old contact fields into one
contact for that office. It uses **Office** for a phone or email with no
name and creates no contact for blank fields. Rolling back stops if the old
fields cannot hold all the people or their positions.

### Insurance companies

At `/insurance-companies`, enter a short name, at least one official company
name, an address and one **Official contact**. The official contact's name
is required and the phone number is optional.

Use **Add personal contact** for each person you work with at that insurer.
Only the name is required. Phone number, email and position are optional.
Edit people on the company form, or choose **Remove** and save to delete
them. **Undo** cancels a removal before saving. The form shows up to 25
saved people per page. Save changes before switching pages.

The directory and case screens show the short name. Search the directory
by any company name, address, official contact name or phone, or any of
the four personal contact fields. Each matching insurer appears once.
Expand its personal contact count to see the people and their details.

Migration 0009 uses the previous display name for the initial short name
and retains every existing name as an official name with its original ID.
Review those names before creating letters. Every new demand letter reads
all current official names from the linked insurer. Changing the short name
does not change the official names, and saved letters remain unchanged.

Migration `0012_remove_insurancecompany_department` drops the insurer
department column and its stored values.
It leaves existing Word templates and generated letters unchanged.

Migration 0013 keeps `InsuranceCompany.contact_name` and `phone` as the
single official contact, preserving existing values. Each new
`InsuranceCompanyPersonalContact` has its own ID and a required
`company_id` referencing `InsuranceCompany.id`. A company can have zero or
more people, including people who share a name. Renaming the company keeps
those links intact. Deleting a company also deletes its personal contacts.

Migration 0017 joins the independent Lawyers and directory changes after
both migration histories have run. It makes no additional data changes.

### Django admin

On the local development server you can manage all three directories and
inspect Users, Groups and Permissions without an account. Lists mask tax
IDs. The provider edit form shows the full number. Manage contacts on the
provider form. **Provider contacts** is a separate read-only index.
Edit insurance company
names and personal contacts on the company form. **Insurance companies**
shows each company's official contact. **Official company names** and
**Personal contacts** provide separate read-only indexes.
Anonymous changes update timestamps but have no user history in Django
admin. Outside local development, admin requires a staff login and the
corresponding view, add, change and delete permissions. Grant permissions
on each directory and its related names or contacts as needed.

## Develop

Run `./tools/dev` and visit http://127.0.0.1:8010/.
For a new checkout, first run

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
(umask 077; set -C; python -c 'import secrets; print("DJANGO_DEBUG=True\nDJANGO_SECRET_KEY=" + secrets.token_hex(32))' > .env)
python manage.py migrate
```

Templates live in `main/templates/main/` and `templates/admin/`. Both use
styles from `main/static/main/`.
Run `./tools/check` before handoff and on the merged commit.

If the shared Mac environment predates batch printing, install the added
dependency separately in the main checkout with
`python -m pip install --target .env.deps pypdf==7.4.2`. Local debug
checkouts look beside the shared virtual environment for these packages.
New installations get the PDF merger from `requirements.txt`.

## Parallel development and local integration

Keep reusable fictional providers, insurers, lawyers, cases and templates in the
[main development preview](http://127.0.0.1:8010/) started with `./tools/dev`
from Mac master. The main database and documents persist across restarts
and task cleanup. They are private to this checkout. Git cannot recover
them. Keep [paired backups](#database-and-document-backups) of work you value.

| From the main checkout | Result |
| --- | --- |
| `./tools/task` | List current worktrees. |
| `./tools/task greeting` | Create a branch from committed master with a verified copy of the current development database and documents. |
| `./tools/task --empty setup-test` | Create a migrated task without any copied records or documents, for fresh-install testing. |

Every task has a fresh local secret, a private SQLite file and its own
`case-documents/` directory, including any copied uploads, templates and
letters. Avoid edits while copying. If a copy fails, check the source and
retry. A reservation may temporarily block creation. Check
`./tools/integrate status` and let the owner finish.

In `.worktrees/greeting` activate `.venv`, unset `SQLITE_PATH` and run
`./tools/dev 8011` on a free port. The preview checks its local database,
document references and migration status before starting. Use this preview
for experiments. The task sees a snapshot from creation time. Neither later edits nor Git
merges synchronize records or files. For example, merging a new payments
table preserves master's cases and leaves test payments in the task.
Save any wanted task-only records or files separately before cleanup.
Follow [AGENTS.md](AGENTS.md) to hand off work.

Use [integrate-dms](.agents/skills/integrate-dms/SKILL.md) to review and merge
one selected task on the Mac. `./tools/integrate status` shows reservations.
The integrator reconciles newer master commits and competing migrations in
the task first. From main, `./tools/integrate start greeting` reserves the
reviewed pair of commits and prints a token. With that token,
`./tools/integrate merge "$token"` checks the task, fetches GitHub, checks
master's current database and advances master by fast-forward.

Keep writes to master paused while applying migrations. For pending
migrations the integrator saves a verified `prechange-*` database and
document backup, rehearses on a temporary copy of that backup, then runs
the migrations on master's own database. Allow disk space for both copies.
It checks existing DMS record IDs, database integrity, foreign keys and
file references. Review intentional data conversions separately. With no
pending migrations, no migration backup is needed. The final checks run
on the merged commit. On failure retain the backup and worktree and follow
the [recovery instructions](.agents/skills/integrate-dms/SKILL.md#3-reserve-and-merge).
Retire only completed work.
Run `./tools/integrate finish "$token"` when done or safely stopped.
No integration command publishes or deploys.

## Release

Use [deploy-dms](.agents/skills/deploy-dms/SKILL.md) for the full release
procedure. For a production release, compare the entire change since the VPS
commit with its migration history before publishing. Migrations and one-time
data changes need separate approval. For a GitHub-only push, stop after
verifying the remote hash.

Reserve the release with `./tools/integrate start-release` from main and
compare its commit with the tested, approved full SHA. For authorized
publication use the [pinned push](.agents/skills/deploy-dms/SKILL.md#3-publish-the-tested-commit).
Verify `git ls-remote github refs/heads/master` returns the same hash.
Keep the reservation through verification, then finish it as above.
For approved database work, first follow the
[staging, backup and migration procedure](.agents/skills/deploy-dms/references/database.md).
From the configured server checkout, run `./ops/deploy FULL_COMMIT_SHA`
with the tested hash. This fetches and fast-forwards to that exact commit,
checks migrations, collects static assets, restarts Gunicorn and checks the
page and CSS through Nginx. It checks pending migrations **after** updating
code and dependencies. It cannot detect a separate data import. Review
changes to systemd and Nginx separately. Keep private settings and databases
off Git.

### Static files and browser updates

Production uses Django’s `ManifestStaticFilesStorage`. Use `{% static %}` in
templates or `static()` in Python for CSS, JavaScript, images and icons.
Do not add version query strings. Each deployment runs `collectstatic` before
restarting Gunicorn. Changed files get new URLs. Leave older versions in
place for pages that are still open. After a deployment, a normal refresh
or navigation loads the new URLs, including in the installed Chrome app.
Local development and the phone preview keep their original filenames.

`./ops/verify-webapp` checks links on live pages against the collected
manifest and verifies the versioned files through private Nginx. It compares
DMS files directly with their sources. If a DMS file starts using references
that Django rewrites during collection, update that check and its tests.

For a restart of the installed app, use
[restart-dms](.agents/skills/restart-dms/SKILL.md). This leaves the checkout,
database, static files and private Nginx in place.

## Server maintenance

The service account sees the checkout read-only at `/opt/dms` inside systemd.
Use `./ops/manage` for management commands. Settings live in `/etc/dms.env`,
SQLite in `/var/lib/dms/db.sqlite3`, and collected assets in `/var/www/dms`.
The systemd unit uses the real checkout path in place of `@CHECKOUT@`.
Nginx uses the server's Tailscale IPv4 address in place of `@TAILSCALE_IP@`
in `/etc/dms-nginx.conf`. Only the private HTTP endpoint on port 8010 is
configured. Revisit HTTPS and authentication before adding sensitive data.

Ubuntu's Nginx binary is installed separately to avoid starting a default
website. During patching, refresh the Ubuntu package index, run
`./ops/install-nginx`, then `systemctl restart dms-nginx` and
`./ops/verify-webapp`. Ordinary application releases leave Nginx running.
