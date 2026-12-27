# Third-party notices

## Freefall

Some test data and test ideas in this repository come from **Freefall**
(version 0.3.1, a voice computer-use agent for macOS), which is under the MIT License.
No Freefall code runs as part of Jerry. Jerry's own code was not replaced.

What was taken from Freefall:

| In Jerry | From Freefall | How |
|---|---|---|
| `tests/freefall_adapted/data/voice/*.wav`, `data/voice_bench/*.wav` | `tests/fixtures/voice/`, the voice benchmark clips | copied unchanged (synthetic voices, 16 kHz mono) |
| `tests/freefall_adapted/freefall_data.py` | word and button lists from Freefall's safety tests (purchases, money, sign-in, secret fields, Hinglish requests, everyday clicks and typing) | copied lists, some items left out (noted in the file) |
| `bench/freefall_adapted/data/element_cases.json` | `benchmarks/latency/planner-cases.json` | converted: macOS roles and apps mapped to Windows |
| `bench/freefall_adapted/INVENTORY.md` | the list of Freefall's test files, with the first line of each file's description | a table made from Freefall's files |
| the other files in `tests/freefall_adapted/` and `bench/freefall_adapted/` | test ideas (approval type-ahead, repeated sends, stale elements, change detection, everyday requests, replay of runs) | rewritten from scratch for Jerry's own code |

The licence, as it appears in Freefall:

```
MIT License

Copyright (c) 2026 Freefall contributors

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
