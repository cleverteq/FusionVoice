# Release keys (public halves)

Every `*.pub.pem` here is trusted by devices installed from this project. Make the key pair with
`python tools/release.py keygen --private-dir <folder outside the project>`. The private key never goes in here.
With no key in this folder, devices install no updates.
