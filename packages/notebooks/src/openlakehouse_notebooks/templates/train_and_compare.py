import marimo

__generated_with = "0.25.1"
app = marimo.App(width="medium")


@app.cell
def _():
    import marimo as mo
    import pandas as pd
    from openlakehouse_sdk.notebook import connect

    return connect, mo, pd


@app.cell
def _(mo):
    mo.md(
        """
        # Train and compare models

        Models are trained by the `train_tabular` pipeline (time-based split with an embargo, tracked in MLflow,
        registered as `@challenger`) and scored by `batch_inference` with `@champion`. This notebook talks to the
        platform **as you** through the SDK: anyone can compare; training needs the engineer role, and promotion
        to champion is done on the Models page.

        Set `TRAIN = True` to train two model families on the Gold features first.
        """
    )
    return


@app.cell
def _(connect):
    olh = connect()
    me = olh.whoami()
    user = me["username"]
    TRAIN = False
    MODEL = "markets_ret5d"
    return MODEL, TRAIN, olh, user


@app.cell
def _(MODEL, TRAIN, olh):
    trained = []
    if TRAIN:
        for family in ("lightgbm", "sklearn-linear"):
            hp = {"num_boost_round": 100} if family == "lightgbm" else {}
            trained.append(olh.train(model_name=MODEL, model_family=family, hyperparams=hp)["status"])
    return (trained,)


@app.cell
def _(olh, pd, trained):
    models = olh.ml_models()
    rows = [
        {
            "model": m["name"],
            "version": v["version"],
            "aliases": ",".join(v["aliases"]),
            "family": v["params"].get("model_family"),
            **{k: v["metrics"].get(k) for k in ("test_ic_mean", "test_hit_rate", "test_rmse")},
            "run_id": v["run_id"],
        }
        for m in models
        for v in m["versions"]
    ]
    versions = pd.DataFrame(rows)
    n_models = len(models)
    n_versions = len(rows)
    _ = trained
    return n_models, n_versions, versions


@app.cell
def _(olh, versions):
    latest = [r for r in versions["run_id"].head(2).tolist() if r] if len(versions) else []
    comparison = olh.ml_compare(latest) if len(latest) == 2 else None
    differing = comparison["differing_params"] if comparison else []
    return comparison, differing


@app.cell
def _(differing, mo, n_models, n_versions, user, versions):
    mo.vstack(
        [
            mo.md(f"**{n_models}** registered model(s), **{n_versions}** version(s) (read as `{user}`)"),
            mo.ui.table(versions, label="Model versions"),
            mo.md(f"Latest two runs differ in: `{', '.join(differing) or 'nothing'}`"),
        ]
    )
    return


if __name__ == "__main__":
    app.run()
