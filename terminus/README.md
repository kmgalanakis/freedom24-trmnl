# Terminus extensions

This folder holds two Terminus extensions. Both poll the sidecar's `/portfolio` endpoint and render it as a screen.
Add both to a playlist, and the device rotates between them.

| Folder | Extension | What it shows |
| --- | --- | --- |
| `portfolio/` | Freedom24 Portfolio | Totals, profit or loss, and every holding |
| `performance/` | Freedom24 Performance | A two-week chart, daily changes, and holdings of 1% or more |

Each folder holds two files in the format that Terminus itself exports and imports:

| File | Contents |
| --- | --- |
| `configuration.yml` | The extension settings and its exchange, which is the URL Terminus polls. |
| `template.html.liquid` | The Liquid template that renders the screen. |

## Portfolio screen

- The portfolio total in `BASE_CURRENCY`.
- A 3×2 grid: change today, total profit or loss, invested amount, cost basis, cash, and the largest holding.
- An allocation bar with one segment for each holding of 0.5% or more.
- A table of up to 12 holdings, largest first. Holdings of 1% or more get two lines with name, quantity × price, and percentages. Smaller holdings get one compact line.

## Performance screen

- The portfolio total, and a badge with the change over the last two weeks.
- A 3×2 grid: change today, total profit or loss, invested amount, the two-week high and low, and cost basis.
- A line chart of the portfolio value at each weekday close, ending at the live value. The open circle marks now.
- A row of bars with the change on each day. A filled bar is a gain, and an outlined bar is a loss.
- A table of the holdings of 1% or more, with value, weight, two-week change (`2W`), today's change, and profit or loss.

The chart prices today's holdings at each past close. It ignores trades and deposits inside the two weeks.
See [History](../README.md#history) in the main README.

## Shared behavior

Negative values are bold and underlined. Cells and badges for a negative total turn black.
If the sidecar returns an error, the screen shows the error text in place of the numbers.

## Set it up

You need a running sidecar first. See the main [README](../README.md). Repeat these steps for each extension you want.

1. Zip the two files of one extension. The zip must hold them at its top level, not inside a folder:

   ```bash
   cd terminus/performance && zip ../../performance.zip configuration.yml template.html.liquid
   ```

   For the portfolio screen, use `terminus/portfolio` and `portfolio.zip`.

2. In Terminus, open **Extensions**, click **Upload**, and attach the zip. Terminus creates the extension and its exchange.
3. Open the new extension. Under **Exchanges**, open the exchange and replace `SIDECAR_HOST` with the LAN address of the machine that runs the sidecar.
   Do not use `localhost`. Terminus runs in its own container, so `localhost` points at Terminus itself.
4. Under **Build Matrix**, choose **Models** and select your device's model. The export format does not include this setting.
5. Save the extension, then click **Build**. Terminus renders a screen for each selected model.
6. Open your device's playlist and add the new screen.

To check the data before you build, open the extension and look at **Data**. It should show the sidecar's JSON under `source_1`.

## Settings

Both `configuration.yml` files set these values:

| Setting | Value | Meaning |
| --- | --- | --- |
| `kind` | `poll` | Terminus fetches the exchange URL on a schedule. |
| `interval`, `unit` | `15`, `minute` | Terminus polls every 15 minutes. |
| `mode` | `text` | Terminus renders the template as text, not as dithered art. |
| `exchanges[0].template` | `http://SIDECAR_HOST:8090/portfolio` | The sidecar's `/portfolio` endpoint. |

## Screen size

Both layouts were made for the model "Amazon Kindle PW 7th Gen (Custom)": 1072×1448 pixels, scale factor 1.6, rotation 0, 8-bit grayscale.
Terminus divides the size by the scale factor, so a template has about 670×905 CSS pixels to fill.

For another model, compute the same CSS size and compare.
If content is cut off at the bottom, lower the font sizes or the chart height in the `<style>` block.
On the portfolio screen, you can also lower the `limit: 12` in the holdings loop.

Terminus removes some CSS properties from templates, such as `row-gap`, `column-gap` and `inset`. Use `gap`, `left` and `top` instead.

## Keep the copies in sync

Terminus stores the live copy of each extension.
When you change an extension in Terminus, click its **Download** link on the **Extensions** page and unzip the export over the two files in its folder.

Before you commit, check two things:

- The export holds your real sidecar address in the exchange `template`. Replace it with `SIDECAR_HOST`.
- Terminus saves the template with Windows line endings. Convert them back to Unix line endings, so the diff shows only real changes:

  ```bash
  sed -i '' $'s/\r$//' template.html.liquid
  ```

  On Linux, drop the `''` after `-i`.
