M-GRILL CRM - SaaS V1.1

Naye features:
- Follow-up mein date ke saath exact time
- Call Reminder, Quotation Follow-up, Site Visit, Payment aur General Reminder type
- Reminder exact time, 15 min, 30 min, 1 hour ya 1 day pehle
- WhatsApp reminder recipients:
  919465702447
  917508523367
- Render Cron Job har 5 minute due reminders check karega
- Manual "Send reminder now" button
- Dashboard par due aur upcoming call list

WhatsApp Cloud API ke liye Render Environment Variables:
WHATSAPP_TOKEN
WHATSAPP_PHONE_NUMBER_ID
WHATSAPP_API_VERSION=v23.0
WHATSAPP_REMINDER_TEMPLATE=crm_call_reminder
WHATSAPP_TEMPLATE_LANGUAGE=en
REMINDER_RECIPIENTS=919465702447,917508523367

Meta approved template body mein 6 variables isi order mein hone chahiye:
1. Reminder type
2. Customer name
3. Customer phone
4. Follow-up date
5. Follow-up time
6. Follow-up note

Suggested template text:
"{{1}}: Customer {{2}} ({{3}}) ka follow-up {{4}} ko {{5}} baje hai. Note: {{6}}"

Important:
- Dono receiving numbers ne business ko WhatsApp messaging ke liye opt-in diya hona chahiye.
- Business-initiated reminder ke liye Meta-approved template zaroori hai.
- WhatsApp token code/GitHub mein kabhi save na karein; Render secret environment variable mein hi add karein.
