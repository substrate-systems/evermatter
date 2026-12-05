## ADDED Requirements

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

- **WHEN** the Estonian pack is installed and the list does not name it
- **THEN** no picture is read with the Estonian pack

#### Scenario: A scanned PDF page keeps routing by script

- **WHEN** the list is configured and OCR reads a scanned PDF page
- **THEN** OCR detects the page's script and reads it with that script's installed models

### Requirement: OCR routes by script whenever the always-read list cannot apply

OCR SHALL route each picture by detected script, as the requirement "OCR reads an image with the installed models for its script" states, when no always-read list is configured, when no listed model can read, and on every Cloud cell, whose OCR SHALL ignore the list. When the OCR engine cannot list its installed models, OCR SHALL ignore the list and read as it does without one.

#### Scenario: No list keeps routing by script

- **WHEN** no always-read list is configured
- **THEN** OCR detects each picture's script and reads it with that script's installed models

#### Scenario: No listed model can read

- **WHEN** the list names only models that are vertical or not installed
- **THEN** OCR routes the picture by detected script

#### Scenario: The engine cannot list its models

- **WHEN** the list is configured and Tesseract does not name its tessdata directory
- **THEN** OCR reads as it does without the list

#### Scenario: A Cloud cell ignores the list

- **WHEN** a Cloud cell's environment carries an always-read list
- **THEN** its OCR routes every picture by detected script

### Requirement: The doctor reports the always-read model list

When an always-read OCR model list is configured, the doctor SHALL report the models that read every picture and the installed models the list leaves out. It SHALL warn for each listed model that is not installed, and name where to install it. It SHALL warn when the list cannot apply.

#### Scenario: Every listed model is installed

- **WHEN** every model in the list is installed
- **THEN** the doctor passes and names the models that read every picture

#### Scenario: A missing listed model is named

- **WHEN** the always-read list names a Thai model that is not installed
- **THEN** the doctor warns that OCR skips the Thai model
- **AND** it names the model file and the tessdata directory to put it in

#### Scenario: The list cannot apply

- **WHEN** the list is set on a Cloud cell, or Tesseract cannot list its models
- **THEN** the doctor warns that the list is ignored and says why
