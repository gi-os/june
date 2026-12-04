# Word lists

## `bip39_english.txt`

The BIP-39 English word list: the 2,048 words a crypto wallet's recovery phrase (12, 15, 18, 21 or 24 of them) is made of. June
uses it for one thing: `redact_text.py` takes a run of those words out of mail and texts before anything reads them. The file is
data: it is read as text, never run or imported.

- **Source:** the `bitcoin/bips` repository on GitHub, `bip-0039/english.txt`, at commit `1c7f8c0385d6984efd52e6e05f9cc087f9608b54`
  (https://github.com/bitcoin/bips/blob/master/bip-0039/english.txt). Credit: the authors of BIP-39, named in the header of
  https://github.com/bitcoin/bips/blob/master/bip-0039.mediawiki.
- **Checks** (a test makes them): 13,116 bytes, 2,048 lines, every word lower-case `a` to `z`, in order, no repeats; git blob id
  `942040ed50f7205cafc465496229128ba4f78e75`; SHA-256
  `2f5eed53a4727b4bf8880d8f3f199efc90e58503646d9ff8eff3a2ed3b24dbda`.
- **Licence:** MIT. The BIP's own header says "License: MIT", and its Copyright section says "This BIP falls under the MIT License."
  The word list is part of that BIP. The licence text:

```
MIT License

Copyright (c) the authors of BIP-39 (see the header of the BIP linked above)

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```
