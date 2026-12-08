# Intel_Core_Tester

Tests for failing cores, especially written for 13th and 14th Gen Intel Core
desktop processors.

This is a small, single-file Python tool for Windows. It runs the same piece of
work over and over, pinned to one CPU core at a time, and keeps score. If one
core keeps crashing or keeps getting the wrong answer while the others are
fine, you have found your bad core. It then tells you what to do about it, in
plain language: cap that core's speed, disable it, check your voltage settings,
or file a warranty claim.

It keeps a crash-proof log, so if your PC blue-screens in the middle of a test,
you can pick up exactly where it left off, and the crash itself gets counted
against the core that was being tested.


## Background: why this tool exists

Starting in 2023, owners of Intel's 13th and 14th Gen Core desktop processors
(the "Raptor Lake" family, especially the i7 and i9 K-series chips) began
reporting random crashes: games failing with out-of-memory or decompression
errors, blue screens, programs crashing for no obvious reason. At first these
were blamed on games, drivers or overclocking.

In July 2024 the problem went mainstream:

- Alderon Games, the studio behind Path of Titans, said its Raptor Lake servers
  and client machines were failing at a near 100% rate and that it was moving
  its servers to AMD.
  [Tom's Hardware](https://www.tomshardware.com/pc-components/cpus/game-publisher-claims-100-crash-rate-with-intel-cpus-alderon-games-says-company-sells-defective-13th-and-14th-gen-chips),
  [PC Gamer](https://pcgamer.com/hardware/processors/dino-survival-game-developer-is-switching-all-its-servers-to-amd-which-experience-100-times-fewer-crashes-compared-to-intel-because-its-only-a-matter-of-time-before-affected-cpus-fail)
- Level1Techs looked at a game developer's crash database and found that 1,431
  of 1,584 decompression crashes over 90 days came from Core i9-13900K and
  i9-14900K machines, and reported a much higher failure rate on Raptor Lake
  servers than expected. Gamers Nexus ran its own investigation in parallel.
  [The Register](https://www.theregister.com/on-prem/2024/07/13/intel-accused-of-selling-defective-raptor-lake-cpus/1314415),
  [HotHardware](https://hothardware.com/news/intel-defective-cpu-investigation)

Intel later named the issue "Vmin Shift Instability". In September 2024 it
said the root cause is a clock tree circuit inside each core that ages faster
than it should under high voltage and high temperature. As it ages, the
minimum voltage the core needs to run correctly (its "Vmin") creeps up, until
the voltage it actually gets is no longer enough and it starts making mistakes.
Intel listed four things that push the voltage too high: motherboard power
settings beyond Intel's guidelines, and three microcode behaviours fixed in
updates 0x125 (June 2024), 0x129 (August 2024) and 0x12B (September 2024,
which also covers the first two).
[Intel community post](https://community.intel.com/t5/Blogs/Tech-Innovation/Client/Intel-Core-13th-and-14th-Gen-Desktop-Instability-Root-Cause/post/1633239),
[Tom's Hardware](https://www.tomshardware.com/pc-components/cpus/intel-finds-root-cause-of-cpu-crashing-and-instability-errors-prepares-new-and-final-microcode-update),
[The Register](https://www.theregister.com/2024/09/26/intel_0x12b_raptor_lake/)

The important part: **the microcode updates stop new damage, but they do not
repair a core that has already degraded.** A chip that was damaged before the
BIOS was updated can stay unstable.

Intel responded by extending the warranty on affected desktop processors by
two years, to five years in total, covering boxed and tray chips and those
sold in prebuilt systems.
[Intel warranty statement](https://intel.com/content/www/us/en/support/articles/000099567.html),
[Tom's Hardware](https://www.tomshardware.com/pc-components/cpus/intel-releases-extended-warranty-details-for-13th-and-14th-gen-chips-list-includes-core-i5-i7-and-i9-processors),
[PC Gamer](https://pcgamer.com/hardware/processors/intel-extends-its-warranty-support-for-13th-and-14th-gen-cpus-by-two-years-but-its-rma-procedure-has-been-anything-but-straightforward-for-some)

### Lawsuits

Several proposed class actions were filed against Intel over the defect:

- August 2024: a buyer of a Core i7-13700K filed a proposed class action in
  federal court in San Jose, California, alleging that Intel knowingly sold
  defective 13th and 14th Gen desktop processors.
  [The Register](https://www.theregister.com/2024/08/01/intel_raptor_lake_lawsuit/),
  [AboutLawsuits.com](https://www.aboutlawsuits.com/intel-raptor-lake-class-action-lawsuit-core-13th-and-14th-generation-processors-defective/)
- November 2024: a further class action complaint was filed, claiming breach
  of warranty, fraud and negligent misrepresentation over the voltage defect.
  [TechSpot](https://www.techspot.com/news/105470-intel-sued-over-instability-issues-raptor-lake-cpus.html),
  [Game Rant](https://gamerant.com/intel-class-action-lawsuit-raptor-lake-cpus-stability-degradation-issues/),
  [The Register](https://www.theregister.com/on-prem/2024/11/06/intel-faces-lawsuit-over-raptor-lake-voltage-issues/422771)
- A consolidated case is reported in Delaware federal court
  (1:24-cv-01258, D. Del.).
  [OpenClassActions](https://openclassactions.com/lawsuits/product-liability/intel-raptor-lake-processor-instability-class-action-lawsuit.php)

Check the current status of these cases yourself; this README does not track
them and is not legal advice.

### Why test one core at a time?

A degraded chip often looks fine under a full-load stress test. When every
core is busy, the CPU runs all of them at a lower, safer clock. When only one
or two cores are busy, it boosts its "favoured" cores to their highest clock
and voltage, and that is exactly where a degraded core starts making mistakes.

This tool was written after chasing exactly that on an i9-14900K. The machine
was blue-screening and even the compiler was crashing at random. A 15-minute
all-core test ran over 15,000 compiles with zero errors. Testing one core at a
time found the culprit within a few minutes: one P-core failing about one run
in nine, while the other seven were perfect.


## Requirements

- Windows 10 or 11, 64-bit
- Python 3.9 or newer (no extra packages)
- Up to 64 logical processors (one processor group). That covers every
  consumer desktop CPU.


## Quick start

```
git clone https://github.com/joncastillo/Intel_Core_Tester
cd Intel_Core_Tester
python coretest.py run
```

That runs a 10-minute parallel phase and then 50 rounds of one-core-at-a-time
testing, and prints a report with recommendations at the end.

Close other heavy programs first and save your work: the point of this test is
to find a fault, and a faulty CPU can blue-screen.

If your PC crashes during the test, log back in and run:

```
python coretest.py resume
```

or start the test with `--autoresume` and it will continue by itself after
you log in (see below).


## How it tests, step by step

1. **Maps your CPU.** It asks Windows for the CPU layout
   (`GetSystemCpuSetInformation`) and works out which logical processors
   belong to which physical core, and which cores are P-cores (performance)
   and which are E-cores (efficiency). On an i9-14900K that is 8 P-cores with
   two threads each and 16 E-cores.

2. **Takes a snapshot of your system.** CPU model, motherboard, BIOS version,
   CPU microcode revision, RAM size and speed, and how many blue screens
   Windows has recorded in the last 14 days. These go into the report and
   shape the advice (for example, whether your microcode already has Intel's
   voltage fix).

3. **Creates a session folder** under
   `%LOCALAPPDATA%\cpu-coretest\sessions\<date-time>`. Everything about the
   test lives there: the settings, the progress and every single result.

4. **Phase 1: parallel (all cores busy).** It starts one worker per logical
   processor and locks each one to its own processor. Every worker runs the
   test workload in a loop until the time is up (10 minutes by default). This
   is the heat and power stress: the whole chip is loaded at once.

5. **Phase 2: one core at a time.** It locks the work to a single physical
   core (both threads of a P-core, or one E-core), runs it once, moves to the
   next core, and goes round all the cores again and again (50 rounds by
   default). Only one core is busy at a time, so it can boost to its highest
   clock and voltage. This is where degraded cores usually show up.

6. **Each run, in detail:**
   - It writes a "start" line to the log and forces it onto the disk.
   - It runs the workload in a separate child process, which inherits the
     core lock.
   - It records how long it took and what happened:
     - **ok**: finished and gave an answer
     - **crash**: the process failed (for example a compiler internal error)
     - **timeout**: it hung for longer than the limit (2 minutes by default)
   - It writes the result line and forces that onto the disk too.

7. **Checks the answers.** The workload is deterministic: on a healthy CPU it
   gives exactly the same answer every time. Afterwards, the most common
   answer is taken as the correct one, and any run that finished normally but
   gave a different answer is marked **wrong**. That is a silent computation
   error, the most dangerous kind, because nothing visibly crashed.

8. **Survives blue screens.** The progress file is rewritten safely after
   every run, and the logs are forced onto the disk line by line. When you
   resume after a crash:
   - it finds the run that had started but never finished,
   - it asks the Windows event log what happened after that moment:
     a bugcheck (blue screen) and its code, an unclean restart with no
     bugcheck, or a normal power-off,
   - in phase 2, a blue screen is counted as an error against the core that
     was being tested; in phase 1 every core was busy, so it is recorded but
     not blamed on any one core,
   - a power-button press or normal shutdown is not counted as an error.
   Safety limits: a core that causes two blue screens is skipped for the rest
   of the session, and the whole session stops after three blue screens.

9. **Finds the bad core.** For every core it counts runs and errors (crash,
   wrong, timeout, blue screen). A core is flagged as faulty only if it has at
   least two errors and a statistical test says that many errors would be very
   unlikely (p < 0.01) if it were as reliable as the rest of the chip. That
   stops one random glitch from blaming a good core.

10. **Measures each core's speed.** It compares each core's typical run time
    with the other cores of the same type. After you cap a core's speed in the
    BIOS, that core shows up as slower, which confirms the setting landed on
    the core you meant (BIOS and Windows numbering usually match, but not
    always).

11. **Writes the report and recommendations.** Saved as `report.txt` and
    `report.json` in the session folder and printed on screen.


## What the recommendations mean

The advice depends on the pattern of errors:

- **One P-core is faulty** (the classic Raptor Lake pattern). Fix it in this
  order, re-testing after each step:
  1. Cap that core's maximum ratio about 5 steps (500 MHz) below its maximum,
     for example 55 (5.5 GHz) on an i9-14900K. On ASUS boards: Ai Tweaker >
     Performance Core Ratio = By Specific Core > set that P-Core. Leave the
     other cores on Auto.
  2. If it still fails, lower it 2 more steps.
  3. If it still fails, disable that core: Advanced > CPU Configuration >
     Per P-Core Control. Other brands use similar names.

- **Voltage.** Make sure your BIOS has microcode 0x12B or newer, which stops
  the CPU asking for dangerously high voltage. You can also set
  "IA VR Voltage Limit" to about 1500 mV. **Do not undervolt** (negative
  voltage offsets, lower AC load line) while the errors continue: a degraded
  core needs *more* voltage at a given clock, not less, so undervolting makes
  it fail more. Lowering the core's top ratio is what safely lowers its
  voltage.

- **Errors on many cores.** That points at something the cores share (the
  ring bus, the L3 cache, the memory controller) or at the RAM. Disabling
  cores will not help. Turn XMP off, lower the ring/cache ratio a little and
  test the RAM with Memtest86+.

- **Errors only in the parallel phase.** Suspect power delivery or heat. Use
  Intel's default power profile, check temperatures, and consider a slightly
  lower all-core ratio.

- **Any confirmed fault on a 13th/14th Gen chip.** Caps and disabled cores are
  workarounds. The damage usually gets worse over time, and the chip is
  covered by Intel's extended warranty, so consider an RMA.


## Reading the report

```
Phase 2 - one core at a time: 1600 runs, 4 errors, flagged: P4
  core   runs    ok  crash  wrong  tmout  bsod   speed  notes
  P0      200   200      0      0      0     0    100%
  P3      200   200      0      0      0     0    100%
  P4      200   196      4      0      0     0    101%  <-- FAULTY
        - internal compiler error: Segmentation fault ...
```

- **runs / ok / crash / wrong / tmout / bsod**: what happened on that core.
- **speed**: typical speed compared with the other cores of the same type
  (100% is normal). A core you capped in the BIOS should show a lower number.
- **notes**: FAULTY marks a flagged core. With `--compare` it also shows how
  the speed and errors changed against an earlier session.


## Workloads

**builtin** (default). A deterministic mix of SHA-256 hashing, zlib and LZMA
compression with round-trip checks, big-integer modular arithmetic, floating
point maths and integer mixing. About one second per run on a fast core
(`--scale` changes the size).

**cmd**. Your own command. Use this when you already know something that
crashes, because the best test is the thing that actually fails on your
machine. For example, a C compile that was crashing at random:

```
python coretest.py run --workload cmd --cwd C:\path\to\project ^
  --cmd "gcc -O2 -c bigfile.c -o {out}" --out coretest.o
```

`{out}` is replaced by the `--out` file, which is hashed after every run to
catch wrong output. Without `--out`, the command's standard output is hashed.
If you know the correct result hash, pass `--expect <hash prefix>`.


## Commands

```
python coretest.py run [options]       start a new session (parallel, then one core at a time)
python coretest.py resume              continue the latest unfinished session
python coretest.py status              show progress of the latest session
python coretest.py report              print the report again
python coretest.py report --compare <earlier session>
python coretest.py list                list sessions
python coretest.py autoresume on|off   resume automatically after logon
```

Useful `run` options:

| Option | Default | Meaning |
|---|---|---|
| `--parallel-minutes N` | 10 | length of phase 1; 0 skips it |
| `--rounds N` | 50 | rounds of phase 2; 0 skips it |
| `--pcores-only` | off | phase 2 tests only P-cores (faster) |
| `--workload builtin/cmd` | builtin | what to run |
| `--timeout S` | 120 | seconds before a run counts as hung |
| `--autoresume` | off | continue automatically after a crash |
| `--new` | off | start a new session even if one is unfinished |

A good second pass after you have found a suspect core, or after changing a
BIOS setting:

```
python coretest.py run --parallel-minutes 0 --rounds 200 --pcores-only
python coretest.py report --compare <session from before the change>
```


## Automatic resume after a blue screen

`--autoresume` (or `python coretest.py autoresume on`) puts a small
`cpu-coretest-resume.cmd` file in your Startup folder. After a crash, when you
log in, it waits 60 seconds (press Ctrl+C in its window to cancel) and then
resumes the session. It needs no administrator rights, and it removes itself
when the session finishes. `python coretest.py autoresume off` removes it at
any time.


## Running the unit tests

```
python -m unittest -v test_coretest
```

They check the analysis, crash recovery, blue-screen attribution and
recommendations without touching real hardware.


## Disclaimer

This tool loads your CPU heavily and is meant to expose faults, so it can make
an unstable PC crash. Save your work first. It does not change any BIOS or
Windows settings itself; every change it suggests is yours to make. Passing
this test does not prove a CPU is healthy, it only means this workload did not
catch a fault. Not affiliated with or endorsed by Intel.


## References

- Tom's Hardware: Game publisher claims 100% crash rate with Intel CPUs
  https://www.tomshardware.com/pc-components/cpus/game-publisher-claims-100-crash-rate-with-intel-cpus-alderon-games-says-company-sells-defective-13th-and-14th-gen-chips
- PC Gamer: Dino survival game developer is switching all its servers to AMD
  https://pcgamer.com/hardware/processors/dino-survival-game-developer-is-switching-all-its-servers-to-amd-which-experience-100-times-fewer-crashes-compared-to-intel-because-its-only-a-matter-of-time-before-affected-cpus-fail
- The Register: Intel accused of selling defective Raptor Lake CPUs
  https://www.theregister.com/on-prem/2024/07/13/intel-accused-of-selling-defective-raptor-lake-cpus/1314415
- HotHardware: Game studio claims Intel is selling defective CPUs
  https://hothardware.com/news/intel-defective-cpu-investigation
- Intel: Intel Core 13th and 14th Gen Desktop Instability Root Cause
  https://community.intel.com/t5/Blogs/Tech-Innovation/Client/Intel-Core-13th-and-14th-Gen-Desktop-Instability-Root-Cause/post/1633239
- Tom's Hardware: Intel finds root cause of CPU crashing and instability errors
  https://www.tomshardware.com/pc-components/cpus/intel-finds-root-cause-of-cpu-crashing-and-instability-errors-prepares-new-and-final-microcode-update
- The Register: Intel 0x12B microcode for Raptor Lake
  https://www.theregister.com/2024/09/26/intel_0x12b_raptor_lake/
- Intel: Gen 13/14 desktop processors warranty statement
  https://intel.com/content/www/us/en/support/articles/000099567.html
- Tom's Hardware: Intel releases extended warranty details for 13th and 14th Gen chips
  https://www.tomshardware.com/pc-components/cpus/intel-releases-extended-warranty-details-for-13th-and-14th-gen-chips-list-includes-core-i5-i7-and-i9-processors
- PC Gamer: Intel extends its warranty support by two years
  https://pcgamer.com/hardware/processors/intel-extends-its-warranty-support-for-13th-and-14th-gen-cpus-by-two-years-but-its-rma-procedure-has-been-anything-but-straightforward-for-some
- The Register: Intel hit with class action lawsuit for Raptor Lake failures
  https://www.theregister.com/2024/08/01/intel_raptor_lake_lawsuit/
- AboutLawsuits.com: Intel Raptor Lake class action lawsuit
  https://www.aboutlawsuits.com/intel-raptor-lake-class-action-lawsuit-core-13th-and-14th-generation-processors-defective/
- TechSpot: Intel is being sued over the instability issues in its Raptor Lake CPUs
  https://www.techspot.com/news/105470-intel-sued-over-instability-issues-raptor-lake-cpus.html
- Game Rant: Intel hit with new class action lawsuit
  https://gamerant.com/intel-class-action-lawsuit-raptor-lake-cpus-stability-degradation-issues/
- The Register: Intel faces lawsuit over Raptor Lake voltage issues
  https://www.theregister.com/on-prem/2024/11/06/intel-faces-lawsuit-over-raptor-lake-voltage-issues/422771
- OpenClassActions: Intel 13th and 14th Gen CPU crash class action lawsuit
  https://openclassactions.com/lawsuits/product-liability/intel-raptor-lake-processor-instability-class-action-lawsuit.php
