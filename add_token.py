#!/usr/bin/env python3
"""
Helper script to add CaliberDesk page token to .env file
Run this after you've generated the token from Graph API Explorer
"""

import sys
import re
from pathlib import Path

def add_token_to_env(token):
    """Add the page token to .env file"""
    env_file = Path(__file__).parent / ".env"
    
    if not env_file.exists():
        print(f"Error: .env file not found at {env_file}")
        return False
    
    # Read current content
    with open(env_file, 'r') as f:
        content = f.read()
    
    # Validate token format (basic check)
    if not token or len(token) < 50:
        print("Error: Token appears to be invalid (too short)")
        print(f"Token length: {len(token) if token else 0}")
        return False
    
    # Replace the token
    new_content = re.sub(
        r'FB_PAGE_TOKEN=.*',
        f'FB_PAGE_TOKEN={token}',
        content
    )
    
    if new_content == content:
        print("Error: Could not find FB_PAGE_TOKEN in .env file")
        return False
    
    # Write back
    with open(env_file, 'w') as f:
        f.write(new_content)
    
    print("✓ Token added successfully!")
    print(f"✓ File updated: {env_file}")
    return True

if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("Usage: python add_token.py <your_page_token>")
        print("\nExample:")
        print("  python add_token.py EAAbRZB96n4UIBTcK8C3Y3jPxzxIkp...")
        print("\nTo get your token:")
        print("  1. Go to https://developers.facebook.com/tools/explorer")
        print("  2. Click 'Generate Access Token'")
        print("  3. Select CaliberDesk page and grant permissions")
        print("  4. Copy the token from the 'Access Token' field")
        print("  5. Run this script with the token")
        sys.exit(1)
    
    token = sys.argv[1]
    if add_token_to_env(token):
        print("\n" + "="*60)
        print("Setup is now complete! You can run:")
        print("  python poster.py")
        print("="*60)
        sys.exit(0)
    else:
        sys.exit(1)
