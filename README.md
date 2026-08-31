# SOScope

A Python toolset for analyzing JaCoCo XML code coverage reports. Parses coverage data, stores it in SQLite, and provides a web dashboard, PDF reports, and CSV exports for monitoring test coverage across multi-module Java projects.

## Features

- **XML Parsing**: Extracts coverage metrics (instructions, branches, lines, methods, classes) from JaCoCo XML reports
- **SQLite Storage**: Stores parsed data with incremental build tracking
- **Web Dashboard**: Interactive single-page application with charts, filtering, search, and dark/light theme
- **PDF Reports**: Generate 6-page print-quality reports with charts and trends
- **Build Diff**: Compare coverage between builds to identify regressions and improvements
- **CSV/JSON Export**: Export filtered coverage data
- **Smart Filtering**: Automatically excludes non-testable classes (constants, abstracts, generated code)

## Quick Start

### Prerequisites

- Python ≥ 3.10
- `wkhtmltopdf` (for PDF generation)

### Installing `wkhtmltopdf`

#### Windows

Run `install-wkhtmltopdf.bat` (right-click → *Run as administrator*, or double-click — it self-elevates). The script downloads, silently installs, and adds `wkhtmltopdf` to your user PATH automatically:

```
install-wkhtmltopdf.bat
```

Open a new terminal after it finishes so the updated PATH takes effect.

#### Debian Linux

```
sudo apt install wkhtmltopdf
```

### Installation

```bash
pip install .
```

### Usage

```bash
# Parse JaCoCo XML reports into database
python extract_coverage.py 

# Start web dashboard
python server.py

# Generate PDF report
python report.py

# Compare builds
python diff_coverage.py

# Export to CSV
python export_coverage.py
```

## Project Structure

```
echantillon-jacoco/
├── extract_coverage.py    # Core parser: XML → SQLite
├── server.py              # HTTP server with REST API
├── dashboard.html         # Web dashboard SPA
├── detail.html            # Detail view page
├── report.py              # PDF report generator
├── report_diff.py         # Diff PDF generator
├── diff_coverage.py       # Build-to-build comparison
├── export_coverage.py     # CSV/JSON export
├── schema_migrations.py   # Database migration system
├── install-wkhtmltopdf.bat # Windows installer helper for wkhtmltopdf
├── coverage.db            # SQLite database
├── pyproject.toml         # Project metadata & dependencies
└── test_*.py              # Unit tests
```

## Database Schema

10 tables tracking coverage across builds:

- **project**: Project metadata
- **modules**: Module coverage per build
- **packages**: Package coverage per build
- **classes**: Class coverage per build
- **methods**: Method coverage per build
- **module_builds**: Module trends across builds
- **package_builds**: Package trends across builds
- **method_builds**: Method trends across builds

## API Endpoints

The server provides REST API endpoints for:

- Module/package/class/method coverage data
- Build history and comparison
- Filtered and paginated results
- Search across all entities

## Dependencies

- `lxml >= 4.9.0` (XML parsing)
- `wkhtmltopdf` (PDF generation, external)

## License

MIT