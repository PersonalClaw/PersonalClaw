### Added

- **An app's manifest can declare how its account signs in to a service, in `settings.signIn`: the service's addresses, the scopes it asks for and the features they serve. Validation refuses one it may not declare, naming the field, and until this core can sign an app in, an app that declares one is refused at install.**
