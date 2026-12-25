## MODIFIED Requirements

### Requirement: A personal install can read every picture with one configured model list

When a personal install configures an always-read OCR model list, OCR of a picture SHALL read it once with the listed models that are installed, together and without script detection. A listed name SHALL match an installed model by its full name or its base name. The pass SHALL leave out vertical-text models and listed models that are not installed. While the combined pass applies, installed models that the list leaves out SHALL NOT read pictures. PDF pages SHALL keep routing by detected script.

#### Scenario: A configured list reads a photographed page once

- **WHEN** the always-read list names English and the Arabic script model, both are installed, and a photo holds Arabic text
- **THEN** OCR reads the photo in one pass with both models
- **AND** no script detection runs for that photo

#### Scenario: A script model installed by a distribution package matches its base name

- **WHEN** the list names `Latin` and the install holds the script model as `script/Latin`
- **THEN** the combined pass reads with `script/Latin`

#### Scenario: A vertical model in the list stays out of the pass

- **WHEN** the always-read list names a vertical Japanese model that is installed
- **THEN** the combined pass does not include that model

#### Scenario: A listed model that is not installed is skipped

- **WHEN** the always-read list names a Thai model that is not installed
- **THEN** OCR reads with the listed models that are installed

#### Scenario: An installed model the list leaves out reads nothing

- **WHEN** the Estonian pack is installed, the list does not name it, and the combined pass finishes
- **THEN** no picture is read with the Estonian pack

#### Scenario: A scanned PDF page keeps routing by script

- **WHEN** the list is configured and OCR reads a scanned PDF page
- **THEN** OCR detects the page's script and reads it with that script's installed models

## ADDED Requirements

### Requirement: A Picture Is Read By Script When The Combined Pass Is Ruled Out

When a stop or repeated restarts rule the combined pass out, OCR SHALL read the picture with the listed models whose name or letters match its detected script, or the installed ones when none does, and beside them with the installed vertical models that match. Without a script, or a match among the installed models for horizontal text, the first listed model SHALL read. When that would repeat a stopped combined pass, OCR SHALL NOT read again.

#### Scenario: The combined pass is stopped

- **WHEN** the combined pass reaches its limit and a listed model matches the photo's detected script, Arabic
- **THEN** OCR reads the photo with the listed models that match and marks the text as incomplete

#### Scenario: The script has vertical models

- **WHEN** the list names English and the Japanese script model, that model and the vertical Japanese models are installed, the combined pass reaches its limit and the detected script is Japanese
- **THEN** OCR reads the photo with the listed Japanese model and with the vertical models, and keeps the better reading

#### Scenario: The list holds only the models of the script

- **WHEN** the list names one Japanese model, its pass reaches its limit and the detected script is Japanese
- **THEN** OCR reads the photo with no model again, the vertical ones included

#### Scenario: No listed model reads the script of a stopped picture

- **WHEN** the combined pass reaches its limit and only an installed model that the list leaves out matches the detected script
- **THEN** OCR reads the photo with that model and marks the text as incomplete

#### Scenario: A listed model has a similar name

- **WHEN** the detected script is Han, the list names the Hangul model, and another installed model matches Han
- **THEN** OCR reads the photo with the model that matches Han

#### Scenario: No script is detected

- **WHEN** the combined pass reaches its limit and script detection finds no script
- **THEN** OCR reads the photo with the first listed model that is installed and marks the text as incomplete
