# Docs

## Overview

The Docs module provides a unified interface for viewing, organizing, and searching documents. The main page
(`/docs`) allows browsing all documents with filtering and search.

![docs-page.png](docs-page.png)

## Supported Formats

The Docs module supports the following file types:

* **eBooks** - EPUB, MOBI
* **PDFs** - PDF
* **Office Documents** - DOCX, DOC, ODT
* **Comic Books** - CBZ, CBR, CBT, CB7

## Browsing Documents

The Docs page displays all documents sorted by published date by default. You can change the sort order to:

* **Published Date** - When the document was published
* **Size** - File size
* **Title** - Alphabetical by title

When using search, results are sorted by relevance.

## Inline Viewers

Documents can be read directly in the browser without downloading:

* **EPUB** - A built-in HTML5 reader renders EPUB files.
* **PDF** - An embedded PDF viewer displays the document.
* **Comic Books** - A dedicated comic viewer displays pages with navigation controls, keyboard shortcuts
  (arrow keys), and a right-to-left mode toggle for manga.

![docs-detail.png](docs-detail.png)

## Authors and Subjects

The Docs module automatically creates collections for authors and subjects extracted from document metadata.

* **Authors** (`/docs/authors`) - Browse documents grouped by author.
* **Subjects** (`/docs/subjects`) - Browse documents grouped by subject.

Some files have an abstract in their Subject field. WROLPi shows that text as the document's description and does not
make a subject of it.

Clicking an author or subject name filters the document list to show only matching documents.

## Searching

Documents are searchable using full-text search across their content and metadata. You can also filter by:

* Author
* Subject
* Language
* File type
* Tags

When indexes for a document are generated, they are searched in the following order of precedence:

1. Title
2. Author
3. Document contents

### Deep Search

The default search matches titles, authors and file names. Turn on **deep search** to also search the contents
of your documents.

* A deep search finds a document by any word in it, however far into the document the word is.
* Put words in quotes to find them next to each other: `"root cellar"`. On the Docs page, a quoted phrase is found
  anywhere in a PDF or eBook. The search of all files only finds a quoted phrase near the start of a long
  document.
* Each result links to the page or chapter which matches best.

Documents added before this was supported are indexed in the background, starting the next time files are
refreshed, uploaded or downloaded after an upgrade. This can take many minutes on a large library; until it
finishes, a deep search only finds words near the start of those documents.

## Cover Images

The Docs module automatically extracts or detects cover images:

* Calibre ebook directories with a `cover.jpg`
* Cover images embedded in EPUB metadata
* First page of PDFs

## Statistics

The statistics page (`/docs/statistics`) provides an overview of your document library including total document
count, format breakdown, total size, and unique author and subject counts.
