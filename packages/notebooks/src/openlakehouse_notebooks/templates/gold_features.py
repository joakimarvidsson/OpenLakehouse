import marimo

__generated_with = "0.25.1"
app = marimo.App(width="medium")


@app.cell
def _():
    import altair as alt
    import marimo as mo
    from openlakehouse_sdk.notebook import connect

    return alt, connect, mo


@app.cell
def _(mo):
    mo.md(
        """
        # Gold daily features

        This notebook reads `gld_markets.fct_daily_features` through the OpenLakehouse API **as you**:
        your role decides what the SQL may do (analysts and viewers cannot write), and the notebook
        server holds no platform credentials of its own.
        """
    )
    return


@app.cell
def _(connect):
    olh = connect()
    me = olh.whoami()
    user = me["username"]
    role = me["role"]
    return olh, role, user


@app.cell
def _(olh):
    row_count = olh.sql("SELECT count(*) AS n FROM lakehouse.gld_markets.fct_daily_features").rows[0][0]
    features = olh.sql(
        """
        SELECT symbol, trade_date, close, ret_1d, vol_20d
        FROM lakehouse.gld_markets.fct_daily_features
        ORDER BY symbol, trade_date
        """,
        limit=10000,
    ).to_pandas()
    return features, row_count


@app.cell
def _(features, mo, role, row_count, user):
    mo.vstack(
        [
            mo.md(f"**{row_count}** rows in `gld_markets.fct_daily_features` (read as `{user}`, role `{role}`)"),
            mo.ui.table(features.head(200), label="fct_daily_features"),
        ]
    )
    return


@app.cell
def _(alt, features, mo):
    chart = (
        alt.Chart(features)
        .mark_line()
        .encode(x=alt.X("trade_date:T", title="Trade date"), y=alt.Y("close:Q", title="Close"), color="symbol:N")
        .properties(height=320, title="Close by symbol")
    )
    mo.ui.altair_chart(chart)
    return (chart,)


if __name__ == "__main__":
    app.run()
