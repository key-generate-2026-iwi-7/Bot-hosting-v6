# Backblaze B2 அமைப்பு (Tamil)

இந்த project Backblaze B2-ஐ S3-compatible backup/restore storage ஆக பயன்படுத்துகிறது.

## Dashboard-ல் செய்ய வேண்டியது
1. `mk-telegram-hosting-storage` bucket Private நிலையில் இருக்கட்டும்.
2. Account → Application Keys → Add a New Application Key செல்லவும். Master Key-ஐ பயன்படுத்த வேண்டாம்.
3. Key Name: `mk-telegram-hosting`.
4. Bucket access: `mk-telegram-hosting-storage` மட்டும்.
5. Read and Write permissions மட்டும் (list/read/write/delete files தேவைப்படும்). Bucket/key administration permissions வேண்டாம்.
6. Prefix blank வைத்திருக்கவும்; project object keys `users/<telegram-id>/files/<filename>` என user-scoped ஆகும்.
7. keyID மற்றும் applicationKey-ஐ பாதுகாப்பான இடத்தில் copy செய்து, chat-ல் பகிர வேண்டாம்.

## .env
`bot/.env.example`-ஐ `bot/.env` என copy செய்து Telegram bot values மற்றும் B2 values நிரப்பவும்:
- `B2_ENDPOINT=s3.us-east-005.backblazeb2.com` (உங்கள் bucket endpoint வேறாக இருந்தால் அதைப் பயன்படுத்தவும்)
- `B2_REGION=us-east-005`
- `B2_KEY_ID` = keyID
- `B2_APPLICATION_KEY` = applicationKey
- `B2_BUCKET=mk-telegram-hosting-storage`

`pip install -r bot/requirements.txt` செய்து project root-ல் `python bot/app.py` இயக்கவும்.

## Storage behavior / caveats
- Uploaded files B2-க்கு copy ஆகும்; local copy தானாக அழிக்கப்படுவதில்லை.
- Local file இல்லாத போது restore முயற்சி; delete நடவடிக்கை local மற்றும் B2 இரண்டிலும் முயற்சிக்கும்.
- Live B2 credentials/network test செய்யப்படவில்லை.
- User-uploaded code host-ல் subprocess-ஆக execute ஆகிறது; இந்த project hardened sandbox வழங்கவில்லை. Public multi-user service-க்கு container isolation, resource quotas, network restrictions, secrets isolation, filesystem confinement, process cleanup ஆகியவை தேவை.
