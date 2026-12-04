# Eval report

**Not measured yet: `evals/ground_truth.csv` holds no labels.**

8 document(s) have been extracted (`cesc_fy24`, `hdfcbank_fy24`, `infy_fy24`, `lt_fy24`, `nh_fy24`, `shriramfin_fy24`, `tatasteel_fy25`, `veto_fy24`), but nothing here has been scored, because scoring requires labels and the labels have to be typed by hand from the PDFs.

This file is not zero-filled on purpose. A report full of 0.0% would read as a pipeline that failed, when what is true is that the measurement has not been taken.

To take it: fill `evals/ground_truth.template.csv` by eye, save it as `evals/ground_truth.csv`, and run `uv run python evals/run.py`.
