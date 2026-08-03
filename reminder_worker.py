from app import app, process_due_reminders

with app.app_context():
    result = process_due_reminders()
    print(result)
