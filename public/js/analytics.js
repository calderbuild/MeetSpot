function trackEvent(eventName, params) {
  params = params || {};
  if (typeof gtag !== "undefined") {
    gtag("event", eventName, params);
  }
  if (typeof _hmt !== "undefined") {
    _hmt.push([
      "_trackEvent",
      "meetspot",
      eventName,
      params.label || params.keyword || "",
      params.value || 0,
    ]);
  }
}
