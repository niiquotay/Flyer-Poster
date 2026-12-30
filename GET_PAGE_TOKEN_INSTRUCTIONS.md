# Getting CaliberDesk Page Access Token

## Current Status
- **Page ID**: 1432626939944433 ✓
- **Page Name**: CaliberDesk ✓
- **Page Token**: ⚠️ NEEDED

## Issue
The CaliberDesk page (1432626939944433) is not accessible through the Graph API with the current user token. This means:
1. The page might be associated with a different Facebook business account
2. Your app hasn't been granted permissions to manage this page
3. You may need to properly set up the app as a page admin tool

## Solution

### Option 1: Use Graph API Explorer (Recommended)
1. Go to https://developers.facebook.com/tools/explorer
2. Make sure you're using the "Flyer Poster" app (ID: 1919729562804546)
3. Click "Generate Access Token" button
4. In the pop-up:
   - Select the **CaliberDesk** page (if available)
   - Grant permissions for:
     - `manage_pages`
     - `pages_read_engagement`
     - `pages_manage_posts`
5. Copy the generated token
6. Paste it into the `.env` file as `FB_PAGE_TOKEN=<your-token>`

### Option 2: Grant App Permissions on Facebook Page
1. Go to the CaliberDesk page on Facebook
2. Navigate to Settings → Apps and websites → Add app
3. Search for "Flyer Poster" (your app)
4. Grant admin access
5. Return to Graph API Explorer and generate a new token (see Option 1)

### Option 3: Verify You're a Page Admin
1. Go to https://www.facebook.com/pages/caliberdesk
2. Check if you have admin access (you should see "You're an admin" or similar)
3. If not, request access from the page admin
4. Once confirmed, follow Option 1

## Testing the Token

Once you have the token, test it with:
```bash
python -c "
import requests
page_id = '1432626939944433'
token = 'YOUR_TOKEN_HERE'
response = requests.get(f'https://graph.facebook.com/v27.0/{page_id}', params={'access_token': token})
print(response.json())
"
```

## Alternative Pages Available
If you have issues with CaliberDesk, here are the pages you currently have access to:
- Omanye Venture Capital (107056328353316)
- Vanaad (1262737150469288)
- SwiftCart (1759390904293629)
- HUB CREW (1519926821630328)

You can update the `.env` to use any of these pages temporarily for testing.

## Need Help?
- Facebook Graph API Docs: https://developers.facebook.com/docs/graph-api/
- Get Page Access Token: https://developers.facebook.com/docs/pages/access-tokens/

---
**Last Updated**: 2026-12-28
