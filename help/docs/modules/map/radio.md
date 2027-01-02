# Radio Coverage

The radio coverage view draws where a transmitter you place on the map would be heard, and where a
station could answer it. It counts the hills and valleys between the two stations, using the
[terrain](terrain.md) on your WROLPi. It runs in your browser and works without the Internet.

**Warning!** This is an estimate, not a measurement. It counts the terrain and the curve of the
earth. It does not count buildings, trees, repeaters, or skywave. Test a link you will depend on.

## Seeing Your Coverage

> To see your coverage, click the 📡 button at the top-right of the map, then click the map where
> your transmitter is.

The button turns blue and the panel opens. The coverage is drawn around the marker as soon as it is
placed, and again whenever you change a number in the panel.

- Drag the marker to move the transmitter, or click **Move** and then click the map. **Move** clears
  the coverage so you can see the map under it; **Cancel** brings it back.
- Click the 📡 button again, or the panel's **X**, to close the view and clear the map.

The radio coverage view, [Nuclear mode](fallout.md), and [Species](species.md) share the same place
on the map, so opening one closes the others.

## Your Station

| Setting | What it means |
|---------|---------------|
| **Band** | Common bands. Choosing one fills in **Frequency**. |
| **Frequency (MHz)** | The frequency you transmit on, from 20 to 20,000 MHz. The model is most sure from 40 to 10,000 MHz: outside that, treat the map with more caution. |
| **Power (W)** | The power your radio transmits with. |
| **Your antenna** | **Handheld**, **Vehicle**, **Base station**, or **Tower** fill in a usual height and gain. Changing the height or gain yourself switches this to **My own**. |
| **Height** | How high your antenna is above the ground where it stands, in feet or meters (the map's scale unit). It starts at 6 ft (or 2 m), about the height of a person. Changing the map's scale unit shows the same height in the other unit, and does not change the coverage. |
| **Gain (dBi)** | The gain of your antenna. |
| **Feedline loss (dB)** | What is lost in the cable between your radio and its antenna. Leave it at 0 for a handheld. |

The height is above the ground, not above sea level. The terrain adds the height of the hill your
antenna stands on.

## The Other Station

The map is of a conversation, so it also needs to know who you are talking to.

| Setting | What it means |
|---------|---------------|
| **Their antenna**, **Height**, **Gain** | As for your station. |
| **Their power (W)** | The power they answer with. A weaker radio can hear you from further away than it can answer. |
| **Sensitivity (dBm)** | The weakest signal a receiver can make out. A more negative number hears further. FM voice radios are near -110 to -120 dBm, and LoRa radios (Meshtastic) near -120 to -135 dBm. The same value is used for both stations. |
| **Reliability** | How sure the link is to be. See [Reliability](#reliability). |
| **Calculate this far around** | How far from the transmitter the coverage is calculated. A shorter distance is drawn in finer detail. |

## The Colors

| Color | Meaning |
|-------|---------|
| Green | **Two-way, strong**: both stations hear each other with at least 10 dB to spare. |
| Yellow | **Two-way, weak**: both stations hear each other, but barely. |
| Purple | **You hear them**: their signal reaches you, and yours does not reach them. |
| Orange | **They hear you**: your signal reaches them, and their answer does not reach you. |
| No color | Neither station hears the other. |

Below the legend, the panel says how much of the area can talk both ways and how far the farthest
such place is. It also says how far the two antennas would see each other over flat ground, which is
a quick check of what height alone gives you.

## Reliability

A radio signal is not steady. It fades and returns through the day and the seasons, and it differs
between two spots a short walk apart. **Reliability** says how much of that you want the map to
allow for.

| Reliability | What the colors mean |
|-------------|----------------------|
| **50% (the median)** | The link works about half of the time, in half of the places like it. This is the largest coverage and the least sure. |
| **75%**, **90%**, **95%** | The link works that share of the time and places. |
| **99%** | The link works nearly always. This is the smallest coverage. |

Choose 50% to see how far you might reach on a good day, and 90% or more for a link you want to
count on. The panel says which you chose beside the result, such as "Two-way 90% of the time".

Reliability changes the map most over rough ground and long distances. Over short, flat paths the
signal is steady, and the setting changes little.

## Terrain

The coverage is only as good as the terrain it reads. The panel says how far apart the elevations
in your terrain file are for the area shown.

- With the **Terrain** map file (see [Map Files](files.md)), there is a sample every few hundred
  meters. Large hills and valleys are counted, and a narrow ridge or a small rise can be missed.
- A finer terrain file covering your area is used automatically when one is in your map directory.
- While a terrain file is still downloading, its finest detail is not there yet. The coverage is
  made from the coarser detail the file already has, and the panel says how coarse that is.
- Without terrain for a place, the panel warns you and treats the ground as flat.

## How the Estimate Is Made

The loss of the signal between the two stations comes from the Longley-Rice model, also called the
Irregular Terrain Model (ITM). It was developed by the United States' Institute for Telecommunication
Sciences and is the model most coverage tools use. WROLPi's copy gives the same answers as the
Institute's own.

It counts:

- The loss of the signal over distance, including how the ground weakens a signal between two low
  antennas.
- Hills and ridges in the way, and the curve of the earth.
- An antenna on high ground reaching further than one in a valley.
- How rough the ground is between the stations.

It covers 20 MHz to 20,000 MHz, and is most sure from 40 to 10,000 MHz. It does not predict
shortwave (HF) skywave, which bounces off the sky and follows different rules.

Keep these in mind:

- **Reliability.** At 50% a real signal is weaker than the map shows about half of the time. Raise
  [Reliability](#reliability) for a link you will depend on.
- **Antennas near the ground.** With nothing but terrain counted, the model is generous to handheld
  radios. Trees and buildings around a person take away much of what it promises.
- **A hilltop transmitter.** Coverage from a ridge or summit depends on exactly where the marker
  is. A marker a short way off the top can lose half of its coverage, so drag it to the highest
  ground and compare.
- **Very short paths.** The model is meant for stations at least 1 km (0.6 miles) apart. Closer
  than that, treat the colors as a rough guide.
