(async () => {
    const store = window.__store;
    /*@include _settle*/
    return { settled: await settlePage(), pendingQueries: pendingQueries() };
})()
