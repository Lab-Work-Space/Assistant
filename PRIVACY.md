# Privacy policy: Assistant-ORG (LabWorkSpace Assistant)

Last updated: 2026-12-23

Assistant-ORG is an internal tool of LabWorkSpace. It is a Discord bot team that works with the company's own Google files and calendars. It is not offered to the public: only one Google account, owned and run by LabWorkSpace, signs in to it.

## Google data the app uses
The app asks for access to Google Calendar, Drive, Docs and Sheets, plus the account's email address. It does not ask for Gmail access. It uses this access only to:

- read, create and change calendar events, files, documents and sheets when a LabWorkSpace member asks the bot to, or when a job the team set up needs it;
- store encrypted backups of the bot's own data in the account's Drive.

## Where data goes
- **AI providers.** To answer a request, the bot sends the text it needs, which can include content read from Google, to the AI model providers it runs on (Anthropic and Google).
- **Document library.** Search questions in the library, also those asked in private Discord rooms, are sent to Google to make search vectors (embedding calls). So is the text of a public document, and of a private one that a founder approved with vectors.
- **Hosting.** The bot and its database run on a private server in Mumbai, India.
- **Discord.** Answers are posted in the company's Discord server.

We do not sell Google data, use it for advertising, or use it to train AI models. We do not share it with anyone else, unless the law requires it.

The app's use of information received from Google APIs follows the [Google API Services User Data Policy](https://developers.google.com/terms/api-services-user-data-policy), including the Limited Use requirements.

## How long data is kept
- Backups: up to 14 days on the server, and the newest 14 daily copies, encrypted, in the company's Google Drive.
- Meeting notes: 90 days by default. Task records: 180 days by default. A request to add a specialist: the asker's account id and words are cleared from the request after the same time as task records. The audit log keeps the account id, and a specialist that was added keeps the skill that was asked for.
- Access can be removed at any time at [myaccount.google.com/permissions](https://myaccount.google.com/permissions). The app then stops reading Google data.

## Security
Sign-in tokens are kept on the server, readable only by the bot's own service account. Traffic to Google uses HTTPS. Secrets are masked in logs.

## Contact
Use the support email shown on the app's Google sign-in screen to ask a question or to have data deleted.

---

## สรุปภาษาไทย
Assistant-ORG เป็นเครื่องมือภายในของ LabWorkSpace ไม่ได้เปิดให้คนทั่วไปใช้ บอทเข้าถึง Google Calendar, Drive, Docs และ Sheets ของบัญชีบริษัทเพียงบัญชีเดียว เพื่อทำงานตามที่ทีมสั่งและเก็บ backup แบบเข้ารหัส ข้อความที่จำเป็นอาจถูกส่งให้ผู้ให้บริการ AI (Anthropic และ Google) เพื่อสร้างคำตอบ เราไม่ขายข้อมูล ไม่ใช้ทำโฆษณา และไม่นำไปฝึกโมเดล AI หากต้องการสอบถามหรือขอลบข้อมูล ติดต่อทางอีเมลที่แสดงในหน้า login ของ Google
