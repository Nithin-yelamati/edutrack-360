# EduTrack 360

A website for running a school: fees, parent messages, attendance, exams, timetable, certificates and ID cards. Built with Django, like the VITS project. Logins: Admin, Accountant, Office staff or teacher, Parent.

## Screenshots

Every name, number and amount here is made up. It is the sample school that `seed_demo` creates.

**Today: fees due, payments to check and what came in**

![Dashboard with fees due, UPI payments to check and a 14-day chart](docs/images/dashboard.png)

| Messages wait for staff to press Send | Weekly timetable |
|---|---|
| ![Messages waiting for approval](docs/images/messages.png) | ![Class 8 A weekly timetable](docs/images/timetable.png) |
| **Exams and marks entry** | **Certificates with a QR code** |
| ![Marks entry progress for each class](docs/images/exam.png) | ![A bonafide certificate ready to print](docs/images/certificate.png) |

**What a parent sees on the phone**

| Fees | Pay by UPI | Results |
|---|---|---|
| ![Fees for two children](docs/images/parent.png) | ![UPI QR code with the amount filled in](docs/images/pay.png) | ![Exam results with grade and rank](docs/images/child-results.png) |

## Start it on Windows

1. Install Python 3.10 or newer from python.org and tick "Add to PATH".
2. Double-click `start.bat`. It installs everything, makes a sample school and opens http://127.0.0.1:8000.

On Mac or Linux:

```bash
python3 -m venv venv && source venv/bin/activate
pip install -r requirements.txt
python manage.py migrate
python manage.py seed_demo
python manage.py runserver
```

### Sample logins

| Role | Username | Password |
|---|---|---|
| Admin | admin | admin-demo-2026 |
| Accountant | accounts | accounts-demo-2026 |
| Teacher | teacher | teacher-demo-2026 |
| Parent | 0000000001 | parent-demo-2026 |

Everything in the sample is made up. The sample UPI ID is not real and the sample phone numbers cannot receive messages.
To try a reminder, edit a student and type your own number. To try a payment, set your own UPI ID in Settings.

## Use it for a real school

1. Delete `db.sqlite3`, then run `python manage.py migrate`, `python manage.py setup_school` and `python manage.py createsuperuser`.
2. **Settings:** school name, address and **UPI ID**.
3. **Fee setup > Class fees:** the amount of each fee for each class, compulsory or optional.
4. **Fee setup > Payment plans:** check the due dates of Yearly, 6 months, Term-wise and Monthly.
5. **Students:** add a student. The schedule is made automatically.

`setup_school` makes classes Nursery to 10, seven fee categories, the academic year and the four plans. All of it can be changed.

## How things work

- **Daily dues.** Dues are worked out from today's date whenever a page opens, so no nightly job is needed.
- **Installments.** Split fees (tuition, transport) are divided by the plan's shares. One-time fees (books, uniform, admission) go in the first installment.
- **Joining mid-year.** On the monthly plan a student pays from the month they join. On other plans they pay the full amount.
- **Different fees for one student.** Use another structure (Staff child), or type an own amount on the student's page. 0 waives a fee.
- **Payments** clear the oldest dues first. A receipt never changes after it is made. An admin can cancel one, with a reason.
- **UPI.** A UPI QR code cannot tell the website that money arrived. The parent types the 12-digit UTR, the office checks it in the bank app and presses Approve, and then the receipt is made. Automatic confirmation needs a payment gateway such as Razorpay or Cashfree.
- **New year.** Fee setup > Academic years copies the fees and plans, can raise fees by a percentage, and moves students up a class.
- **Pay links.** Anyone with a student's pay link can see that student's fees and receipts, so send it only to the parent.

## Parent messages

**Nothing is ever sent by itself.** The system prepares a message; a person with permission checks it and presses Send. This includes scheduled ones: at the chosen time they only join the waiting list.

1. Opening **Messages** (or pressing Check for new) looks for today's absences, late arrivals and early leaves, fees due now or within 3 days, today's payments, and library books due tomorrow or late.
2. Each becomes a draft in the parent's own language. Fee and library reminders repeat after 7 days at the earliest.
3. Tick several and press Review, or open one with Check and send. Edit, change the parent, or cancel.
4. For more than one message, staff must tick that they have checked the list before sending starts.
5. Just before sending, the system checks again. If the fee was paid or the mark was corrected, the message is cancelled.

For exams, bus delays, holidays and emergencies use **New message**: choose classes or students, a template and any details.

- **Consent.** A parent without recorded WhatsApp consent, or who opted out, cannot be messaged, even in an emergency. Those students are listed so the office can phone them. Existing students need their consent recorded once, on Contacts and messages.
- **Languages.** Standard wording is in `Messages > Templates`. Ask a fluent Telugu and Hindi reader to check it before real use. Text typed in Details is not translated.
- **Permissions.** Settings > Staff and permissions: who prepares which kind of message, and who may press Send.
- **Attachments** go as a link, so parents can open them only when the site is online.

### Two ways to send

**By hand (free, works now).** Send opens WhatsApp with the message ready; you press send there and then answer "Yes, sent". WhatsApp gives no delivery report this way.

**WhatsApp Business connection (optional).** Sends an approved list from one button, with delivered, read and failed status, replies and costs. Meta charges for messages. To connect:

1. Set the four `WHATSAPP_...` values and `SITE_URL` from `.env.example`.
2. In Meta's app settings add the webhook `https://your-site/webhook/whatsapp/` with your verify token, and subscribe to `messages`.
3. Create each template at Meta in `en`, `te` and `hi`, with {{1}}, {{2}}... in the order the fields first appear in the wording, and type its name in the template here.
4. Meta allows edited or free wording only within 24 hours of the parent's last message. For anything else use Send by hand.

This connection has automated tests with a pretend WhatsApp, but has not been tried with a real Meta account. SMS is not connected; in India it needs DLT registration and an SMS provider.

## Set up teachers first

Attendance works at once. Exams and the timetable need this, under **Teachers**:

1. **Teachers:** add each one. They get their own login.
2. **Subjects and rooms:** seven subjects are there already. Add rooms if you want room clashes checked and exam seating.
3. **Who teaches what:** for each section, the teacher of each subject, periods a week, class teacher and home room.
4. **School pictures:** logo and principal's signature. Student photos are added on each student's page.

The Admin login acts as the principal: it approves results, leave and substitutes.

## Attendance

- Everyone starts as present. Tap only the others and submit. A class, date and period can be submitted once; after that every change needs a reason and is kept in a list.
- Submitting the whole-day register opens **Parents to notify**, with absent, late and early-leaving students. Choose the guardian and language, then review and send. Period registers do not alert parents, so nobody is told twice.
- Parents ask for leave and confirm absences from their login. Approved leave fills into the register.
- Percentage: late and left early count as present, half day as half. Settings has the minimum percentage and whether approved leave counts as missed.

## Exams

1. **New exam**, then set each class's papers, dates and maximum marks.
2. Teachers enter marks on the page or with the Excel sheet, and confirm them. A teacher can enter only their own subject and section, until the last day you set.
3. An admin approves. Results and ranks are saved. Then **Publish to parents**, as a separate step.
4. Report cards: one PDF for a class, a section, chosen students or the whole school, or a ZIP with one PDF each, with a password if you want.

- Absent counts as zero and fails that paper. An exempted paper is left out of the total.
- Ranks use the percentage. Students who failed get no rank unless the exam says so.
- A correction after approval needs an admin and a reason, and updates totals and ranks.
- Percentages are cut, not rounded, to two places: 90.996 shows as 90.99.
- The "digital signature" on report cards is a picture of the signature, not a legal electronic signature.

## Timetable

- **Make automatically** fills all classes from who teaches what, and lists anything that does not fit. Or drag subjects onto periods; on a phone, tap the subject and then the period.
- One teacher in two classes, or one room with two classes, is always blocked, even when classes have different timings. For the other rules you choose warn or block, in Setup.
- Teachers ask for leave in **My day**. When you approve, every affected class is listed with the teachers who are free, best match first. The check runs again when you press Assign.
- The substitute gets a notice inside the site. Parents see the change in their timetable page. No WhatsApp message goes out by itself.
- Holidays, exam weeks and working Saturdays go in Setup > Holidays and special days. The weekly timetable does not change.

## Certificates and ID cards

First, under **Certificates**:

1. **Setup and branches**: address, affiliation, logo and the principal's signature. The branch code starts every number, for example `MAIN/TC/2026-27/0001`.
2. **Student details**: date of birth, parents, admission date, photo. Download the Excel sheet, fill it and upload it to do the whole school at once.
3. **Settings, Staff**: choose who may prepare, issue or approve. Admin can do everything and acts as the principal.

**Steps.** Pick the student and the certificate, check the preview, send for approval if that kind needs it, then issue. Issuing gives the number and locks the record. A mistake after that is fixed by *Make a new one in its place*; the old number stays in the register as replaced.

**Transfer certificate.** Always needs approval. Unpaid fees, library books, library fines and your own office checks must be clear. The principal can approve without that, but must write why, and it stays in the history. Issuing marks the student as having left and stops their ID card. Parents can ask for it online but collect it from the office; change this in its design.

**Designs.** Change wording, colours, border and signatures beside a live preview, or add your own kind. English, Telugu and Hindi are included. Ask a fluent reader, and check your education board's required TC details, before using the standard wording.

**ID cards.** One student, a section, a class, the school or staff. 8 cards on each A4 sheet, with backs that line up when printed double-sided on the long edge. A replaced card stops being valid.

**Verify.** Anyone can scan the QR code or type the number and code at `/verify/`. QR codes hold the address the site had when the PDF was made, so put the site online at its final address before printing.

The principal's signature is a picture. It is not a legal digital signature.

Branches change certificates and ID cards only. Fees, classes and reports are shared by all branches.

## Put it online with Vercel

1. In Vercel choose **Add New, Project** and import this repository. The settings are in `vercel.json`.
2. Under **Storage**, create a Neon Postgres database and connect it to the project. This sets `DATABASE_URL`. Keep it in the same region as the site.
3. Under **Settings, Environment Variables**, choose one:
   - **Sample school:** `DEMO_PASSWORD`, your own password with 8 or more characters. All sample logins get it. A short one is easy to guess, so use it only with the sample school, never with real student records. The passwords listed above never work online.
   - **Real school:** `DJANGO_SUPERUSER_USERNAME` and `DJANGO_SUPERUSER_PASSWORD` for the first admin.
4. Deploy again. Every push to the main branch then updates the site and its database.

Vercel accepts uploads up to about 4.5 MB, so use smaller photos. With your own domain, also set `ALLOWED_HOSTS`, `CSRF_TRUSTED_ORIGINS` and `SITE_URL`.

## Put it online with Render

1. In Render choose **New, Blueprint** and pick the repository. `render.yaml` sets up the site and the database.
2. Fill in `SITE_URL` and `CSRF_TRUSTED_ORIGINS` (both the full https address), and a username and strong password for the first admin.

Before keeping real school records online, check the limits of the free plans, take regular backups and test restoring one.

## Updating from an earlier version

Copy your old `db.sqlite3` (and `.env`) into this folder and run `start.bat`. Everything already saved is kept.

## Tests

```bash
python manage.py test
```
