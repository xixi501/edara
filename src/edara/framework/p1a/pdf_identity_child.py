"""Fixed, local PDFium first-page reader in the existing parser environment."""
import json
import sys
from contextlib import closing

import pypdfium2 as pdfium


def main():
    with pdfium.PdfDocument(sys.argv[1]) as document:
        with closing(document[0]) as page:
            with closing(page.get_textpage()) as text:
                first_page = text.get_text_bounded()
        print(json.dumps({'first_page':first_page, 'metadata':document.get_metadata_dict()}, ensure_ascii=True))


if __name__ == '__main__':
    main()
