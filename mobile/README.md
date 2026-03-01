# Mobile App (Flutter)

Run this after installing Flutter:
```
flutter create .
```

Then add dependencies:
- `dio`
- `flutter_riverpod`
- `flutter_secure_storage`
- `pdfx`

We'll wire screens:
- Login
- Ask Question
- Answer + Open PDF

## API Base URL
Update `lib/core/config.dart` with the backend URL.
For Android emulator, use `http://10.0.2.2:8000`.
