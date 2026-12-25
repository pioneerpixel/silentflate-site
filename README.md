# silentflate site

The static site for [silentflate](https://github.com/pioneerpixel/silentflate), deployed by Cloudflare Pages. It has no build step.

- `index.html`, `app.js`, `style.css` and `_headers` are the page.
- `data/silentflate/deadlines.json` and `changes.json` are written by silentflate's git export
  (`[export.git]`, branch `main`) after each run that changes them, and `status.json`, the time each page was last read,
  with them and at least every 6 hours. Do not edit them by hand. The page warns when that time is more than 36 hours old.
- `.github/workflows/alerts.yml` runs `.github/alerts.py` after each push of new data and twice a day. It opens one issue,
  assigned to the owner of the repository, with the changes and page faults that no earlier issue lists. What was listed is
  noted in a hidden comment at the end of each issue, so do not edit or delete these issues; closing them is fine. A page
  with the status `PAUSED` is not being read for now, which is no fault: it opens no issue. Tests:
  `python -m unittest discover -s .github`.

## Credits

Portions of this site and its data files are modifications based on work created and
[shared by Google](https://developers.google.com/readme/policies)
([Gemini API pricing page](https://aistudio.google.com/docs/pricing)) and used according to terms described in the
[Creative Commons 4.0 Attribution License](https://creativecommons.org/licenses/by/4.0/). silentflate extracts and
reformats prices and quoted lines.
