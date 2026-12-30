#!/usr/bin/env python3
from poster import Drive, Store

drive = Drive()
files = drive.list_active()
print(f"Total files in Active folder: {len(files)}")

if files:
    # Count by mime type
    by_type = {}
    for f in files:
        mime = f.get('mimeType', 'unknown')
        by_type[mime] = by_type.get(mime, 0) + 1
    
    print("\nFiles by type:")
    for mime, count in by_type.items():
        print(f"  {mime}: {count}")
    
    print("\nFirst 10 files:")
    for i, f in enumerate(files[:10]):
        print(f"  {i+1}. {f.get('name', 'NO NAME')} - {f.get('mimeType', 'NO TYPE')}")
    
    if len(files) > 10:
        print(f"  ... and {len(files) - 10} more")
else:
    print("  No files found")
